package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// workerThreadIDForBead overrides worker-thread allocation for tests. When nil,
// daemon uses --worker-thread-cmd if configured; otherwise live daemon claims
// stay disabled.
var workerThreadIDForBead func(cfg daemonConfig, bead bdReadyEntry) (string, error)

// workerThreadCmdTimeout bounds how long --worker-thread-cmd may take to
// allocate a worker thread ID for one bead before claiming.
var workerThreadCmdTimeout = 30 * time.Second

// workerDispatchStartTimeout bounds how long --worker-dispatch-cmd has to
// acknowledge worker startup via --ack-file / CLAVAIN_WORKER_ACK_FILE.
var workerDispatchStartTimeout = 30 * time.Second

// shutdownGraceTimeout bounds how long shutdownAgents waits after SIGTERM
// before force-killing surviving process groups with SIGKILL.
var shutdownGraceTimeout = 60 * time.Second

var daemonPIDActorPattern = regexp.MustCompile(`^daemon-[0-9]+$`)

// daemonConfig holds daemon runtime configuration.
type daemonConfig struct {
	PollInterval      time.Duration
	MaxConcurrent     int
	MaxComplexity     int
	MinPriority       int // Lower number = higher priority (P0 is highest)
	LabelFilter       string
	ProjectDir        string
	DryRun            bool
	Once              bool // Run one cycle then exit
	WorkerThreadCmd   string
	WorkerDispatchCmd string
}

// agentInfo tracks a running agent subprocess.
type agentInfo struct {
	BeadID         string
	Title          string
	WorkerThreadID string
	PGID           int
	Cmd            *exec.Cmd
	StartTime      time.Time
	LogFile        string

	mu       sync.Mutex
	exited   bool
	exitCode int
}

func (a *agentInfo) markExited(code int) {
	a.mu.Lock()
	a.exited = true
	a.exitCode = code
	a.mu.Unlock()
}

func (a *agentInfo) status() (exited bool, exitCode int) {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.exited, a.exitCode
}

// daemonState holds the daemon's runtime state.
type daemonState struct {
	mu            sync.Mutex
	active        map[string]*agentInfo // bead ID → agent
	activeThreads map[string]string     // worker thread ID → bead ID (in-flight + active)
	failedCount   int
	shutdown      bool
}

func (s *daemonState) isShutdown() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.shutdown
}

func (s *daemonState) setShutdown() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.shutdown = true
}

func (s *daemonState) activeCount() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.active)
}

func (s *daemonState) addAgent(bead string, info *agentInfo) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.active == nil {
		s.active = make(map[string]*agentInfo)
	}
	s.active[bead] = info
	if info.WorkerThreadID != "" {
		if s.activeThreads == nil {
			s.activeThreads = make(map[string]string)
		}
		s.activeThreads[info.WorkerThreadID] = bead
	}
}

func (s *daemonState) removeAgent(bead string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if info, ok := s.active[bead]; ok && info.WorkerThreadID != "" {
		delete(s.activeThreads, info.WorkerThreadID)
	}
	delete(s.active, bead)
}

func (s *daemonState) reserveWorkerThread(workerThreadID, beadID string) (existingBead string, ok bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.activeThreads == nil {
		s.activeThreads = make(map[string]string)
	}
	if existing, taken := s.activeThreads[workerThreadID]; taken {
		return existing, false
	}
	for id, info := range s.active {
		if info.WorkerThreadID == workerThreadID {
			return id, false
		}
	}
	s.activeThreads[workerThreadID] = beadID
	return "", true
}

func (s *daemonState) releaseWorkerThread(workerThreadID string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	delete(s.activeThreads, workerThreadID)
}

func (s *daemonState) recordFailure() {
	s.mu.Lock()
	s.failedCount++
	s.mu.Unlock()
}

func (s *daemonState) failures() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.failedCount
}

func (s *daemonState) isActive(bead string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	_, ok := s.active[bead]
	return ok
}

func (s *daemonState) allAgents() []*agentInfo {
	s.mu.Lock()
	defer s.mu.Unlock()
	agents := make([]*agentInfo, 0, len(s.active))
	for _, a := range s.active {
		agents = append(agents, a)
	}
	return agents
}

// bdReadyEntry represents a bead from `bd ready --json` output.
type bdReadyEntry struct {
	ID       string   `json:"id"`
	Title    string   `json:"title"`
	Priority int      `json:"priority"`
	Labels   []string `json:"labels"`
}

// cmdDaemon is the entry point for the daemon subcommand.
func cmdDaemon(args []string) error {
	cfg, err := parseDaemonFlags(args)
	if err != nil {
		return err
	}

	if !cfg.DryRun && workerThreadIDForBead == nil && cfg.WorkerThreadCmd == "" {
		return fmt.Errorf("daemon: live claim path is disabled — configure --worker-thread-cmd to obtain a worker thread ID before claiming (a daemon PID or coordinator thread ID is insufficient; use --dry-run to inspect eligible beads)")
	}

	// Resolve hook executables before chdir into cfg.ProjectDir so relative paths
	// resolve against the caller's working directory and bad paths fail fast.
	if cfg.WorkerThreadCmd != "" {
		resolved, err := resolveDaemonCommand(cfg.WorkerThreadCmd)
		if err != nil {
			return fmt.Errorf("daemon: invalid --worker-thread-cmd: %w", err)
		}
		cfg.WorkerThreadCmd = resolved
	}
	if cfg.WorkerDispatchCmd != "" {
		resolved, err := resolveDaemonCommand(cfg.WorkerDispatchCmd)
		if err != nil {
			return fmt.Errorf("daemon: invalid --worker-dispatch-cmd: %w", err)
		}
		cfg.WorkerDispatchCmd = resolved
	}

	if !bdAvailable() {
		return fmt.Errorf("daemon: bd binary not found — beads tracker required")
	}

	// Verify project directory
	absDir, err := filepath.Abs(cfg.ProjectDir)
	if err != nil {
		return fmt.Errorf("daemon: cannot resolve project dir: %w", err)
	}
	cfg.ProjectDir = absDir

	if _, err := os.Stat(filepath.Join(cfg.ProjectDir, ".beads")); err != nil {
		if _, err2 := os.Stat(filepath.Join(cfg.ProjectDir, "CLAUDE.md")); err2 != nil {
			return fmt.Errorf("daemon: %s has no .beads/ or CLAUDE.md — not a Sylveste project", cfg.ProjectDir)
		}
	}

	// Change to project dir so bd/ic/git commands find their databases
	if err := os.Chdir(cfg.ProjectDir); err != nil {
		return fmt.Errorf("daemon: cannot chdir to %s: %w", cfg.ProjectDir, err)
	}

	// Create log directory
	logDir := filepath.Join(cfg.ProjectDir, ".clavain", "daemon")
	if err := os.MkdirAll(logDir, 0o755); err != nil {
		return fmt.Errorf("daemon: cannot create log dir: %w", err)
	}

	// Recover any claims stranded between claim and dispatch by a crashed daemon.
	if !cfg.DryRun {
		if err := reconcilePendingClaims(logDir); err != nil {
			return fmt.Errorf("daemon: failed to reconcile pending claims: %w", err)
		}
	}

	state := &daemonState{
		active:        make(map[string]*agentInfo),
		activeThreads: make(map[string]string),
	}

	// Propagate SIGTERM/SIGINT immediately into active allocations and claims.
	sigCtx, stopSignals := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stopSignals()
	ctx, cancel := context.WithCancel(sigCtx)
	watchDone := make(chan struct{})
	go func() {
		defer close(watchDone)
		<-ctx.Done()
		if sigCtx.Err() != nil {
			log.Printf("daemon: received shutdown signal, shutting down")
			state.setShutdown()
		}
	}()
	defer func() {
		cancel()
		<-watchDone
	}()

	mode := "continuous"
	if cfg.Once {
		mode = "one-shot"
	}
	if cfg.DryRun {
		mode += " (dry-run)"
	}
	log.Printf("daemon: started (%s, poll=%s, max=%d, complexity≤%d, priority≤P%d)",
		mode, cfg.PollInterval, cfg.MaxConcurrent, cfg.MaxComplexity, cfg.MinPriority)

	var spawnErrs []error

	// Main loop
	for {
		if state.isShutdown() || ctx.Err() != nil {
			break
		}

		// Reap completed agents
		reapCompleted(state, cfg)

		// Check available slots
		slots := cfg.MaxConcurrent - state.activeCount()
		if slots > 0 {
			beads, err := pollEligible(state, cfg)
			if err != nil {
				log.Printf("daemon: poll error: %v", err)
			} else if len(beads) > 0 {
				// Dispatch up to available slots
				if len(beads) > slots {
					beads = beads[:slots]
				}
				for _, b := range beads {
					if state.isShutdown() || ctx.Err() != nil {
						break
					}
					if cfg.DryRun {
						log.Printf("daemon: [dry-run] would dispatch %s — %s (P%d)", b.ID, b.Title, b.Priority)
					} else {
						if err := spawnAgentContext(ctx, state, cfg, b, logDir); err != nil {
							log.Printf("daemon: spawn %s failed: %v", b.ID, err)
							if !errors.Is(err, context.Canceled) {
								spawnErrs = append(spawnErrs, fmt.Errorf("%s: %w", b.ID, err))
							}
						}
					}
				}
			}
		}

		if cfg.Once {
			// One-shot: wait for all agents to complete, then exit
			if !cfg.DryRun && !state.isShutdown() {
				waitForAgents(state, 0) // 0 = wait indefinitely
			}
			break
		}

		// Sleep until next poll (interruptible by signal)
		select {
		case <-ctx.Done():
		case <-time.After(cfg.PollInterval):
		}
	}

	// Graceful shutdown
	shutdownAgents(state)

	completed := 0
	for _, a := range state.allAgents() {
		if exited, _ := a.status(); exited {
			completed++
		}
	}
	log.Printf("daemon: stopped (agents completed: %d)", completed)
	if cfg.Once && (len(spawnErrs) > 0 || state.failures() > 0) {
		if len(spawnErrs) > 0 {
			return fmt.Errorf("daemon: one-shot cycle failed (%d spawn error(s), %d failed worker(s)): %w",
				len(spawnErrs), state.failures(), errors.Join(spawnErrs...))
		}
		return fmt.Errorf("daemon: one-shot cycle had %d failed worker(s)", state.failures())
	}
	return nil
}

// parseDaemonFlags parses daemon CLI flags.
func parseDaemonFlags(args []string) (daemonConfig, error) {
	fs := flag.NewFlagSet("daemon", flag.ContinueOnError)
	poll := fs.Duration("poll", 30*time.Second, "poll interval")
	maxConc := fs.Int("max-concurrent", 3, "max concurrent agents")
	maxComp := fs.Int("max-complexity", 3, "max bead complexity to dispatch")
	minPri := fs.Int("min-priority", 3, "minimum priority to dispatch (0=P0 only, 3=P0-P3)")
	label := fs.String("label", "", "only dispatch beads with this label")
	projDir := fs.String("project-dir", ".", "project root directory")
	dryRun := fs.Bool("dry-run", false, "log what would be dispatched without spawning")
	once := fs.Bool("once", false, "run one poll cycle then exit")
	workerThreadCmd := fs.String("worker-thread-cmd", "", "executable that allocates and prints a worker thread ID before claiming")
	workerDispatchCmd := fs.String("worker-dispatch-cmd", "", "optional executable invoked after claim succeeds to run the worker")

	if err := fs.Parse(args); err != nil {
		return daemonConfig{}, err
	}

	return daemonConfig{
		PollInterval:      *poll,
		MaxConcurrent:     *maxConc,
		MaxComplexity:     *maxComp,
		MinPriority:       *minPri,
		LabelFilter:       *label,
		ProjectDir:        *projDir,
		DryRun:            *dryRun,
		Once:              *once,
		WorkerThreadCmd:   strings.TrimSpace(*workerThreadCmd),
		WorkerDispatchCmd: strings.TrimSpace(*workerDispatchCmd),
	}, nil
}

// pollEligible fetches eligible beads from `bd ready`.
func pollEligible(state *daemonState, cfg daemonConfig) ([]bdReadyEntry, error) {
	out, err := runBD("ready", "--json")
	if err != nil {
		return nil, err
	}

	var beads []bdReadyEntry
	if err := json.Unmarshal(out, &beads); err != nil {
		// bd ready might return non-JSON (e.g., "No ready issues")
		return nil, nil
	}

	var eligible []bdReadyEntry
	for _, b := range beads {
		// Accepted reviews have a durable supervisor, scoped approval and budget.
		// The generic daemon must not race that supervisor or widen its scope.
		if hasLabel(b.Labels, "autarch-review-managed") {
			continue
		}
		// Skip already-active
		if state.isActive(b.ID) {
			continue
		}

		// Priority filter (lower number = higher priority)
		if b.Priority > cfg.MinPriority {
			continue
		}

		// Label filter
		if cfg.LabelFilter != "" && !hasLabel(b.Labels, cfg.LabelFilter) {
			continue
		}

		// Complexity filter: check bead state
		if cfg.MaxComplexity < 5 {
			comp := getBeadComplexity(b.ID)
			if comp > cfg.MaxComplexity {
				continue
			}
		}

		// Claim freshness: skip if another agent claimed recently
		if isRecentlyClaimed(b.ID) {
			continue
		}

		eligible = append(eligible, b)
	}

	return eligible, nil
}

// hasLabel checks if a label exists in the list (case-insensitive substring match).
func hasLabel(labels []string, filter string) bool {
	f := strings.ToLower(filter)
	for _, l := range labels {
		if strings.Contains(strings.ToLower(l), f) {
			return true
		}
	}
	return false
}

// getBeadComplexity reads the cached complexity from bead state. Returns 3 (moderate) if unknown.
func getBeadComplexity(beadID string) int {
	out, err := runBD("state", beadID, "complexity")
	if err != nil {
		return 3
	}
	s := strings.TrimSpace(string(out))
	// bd state returns "(no complexity state set)" when unset
	if strings.HasPrefix(s, "(") {
		return 3
	}
	c, err := strconv.Atoi(s)
	if err != nil {
		return 3
	}
	return c
}

// isRecentlyClaimed returns true if another session claimed this bead within the stale threshold.
func isRecentlyClaimed(beadID string) bool {
	out, err := runBD("state", beadID, "claimed_at")
	if err != nil {
		return false
	}
	s := strings.TrimSpace(string(out))
	if strings.HasPrefix(s, "(") || s == "0" || s == "" {
		return false // unclaimed
	}
	ts, err := strconv.ParseInt(s, 10, 64)
	if err != nil {
		return false
	}
	age := time.Now().Unix() - ts
	return age < beadClaimStaleSeconds
}

// sanitizeTitle removes characters that could cause shell injection when passed as prompt.
func sanitizeTitle(s string) string {
	r := strings.NewReplacer("`", "", "$", "", "\\", "", "\n", " ", "\r", "")
	cleaned := r.Replace(s)
	if len(cleaned) > 200 {
		cleaned = cleaned[:200]
	}
	return strings.TrimSpace(cleaned)
}

// stripEnvKeys returns a copy of env with the named keys removed.
func stripEnvKeys(env []string, keys ...string) []string {
	drop := make(map[string]struct{}, len(keys))
	for _, k := range keys {
		drop[k] = struct{}{}
	}
	clean := make([]string, 0, len(env))
	for _, entry := range env {
		name, _, _ := strings.Cut(entry, "=")
		if _, skip := drop[name]; !skip {
			clean = append(clean, entry)
		}
	}
	return clean
}

// isCoordinatorThreadID reports whether id matches an inherited coordinator
// thread ID from the daemon's own environment.
func isCoordinatorThreadID(id string) bool {
	for _, key := range []string{"T3CODE_THREAD_ID", "BB_THREAD_ID"} {
		if envVal := strings.TrimSpace(os.Getenv(key)); envVal != "" && envVal == id {
			return true
		}
	}
	return false
}

// runBDClaimAsActor invokes `bd --actor <actor> <args...>` with inherited
// thread and actor environment variables removed so attribution comes strictly
// from the worker actor and refusal details are preserved in the returned error.
func runBDClaimAsActor(actor string, args ...string) error {
	path, err := exec.LookPath("bd")
	if err != nil {
		return fmt.Errorf("bd binary not found on PATH")
	}
	fullArgs := append([]string{"--actor", actor}, args...)
	cmd := exec.Command(path, fullArgs...)
	cmd.Env = stripEnvKeys(os.Environ(), "T3CODE_THREAD_ID", "BB_THREAD_ID", "BD_ACTOR", "BEADS_ACTOR")
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		detail := strings.TrimSpace(stderr.String())
		if detail == "" {
			detail = strings.TrimSpace(string(out))
		}
		if detail != "" {
			return fmt.Errorf("bd %s: %s: %w", strings.Join(fullArgs, " "), detail, err)
		}
		return fmt.Errorf("bd %s: %w", strings.Join(fullArgs, " "), err)
	}
	return nil
}

// releaseUnstartedClaim returns a bead to open and clears its advisory claim
// state as the worker actor when dispatch fails after claiming but before the
// worker process starts. If reopening fails, advisory claim markers are left
// intact so the still-in-progress bead is not marked released. Any rollback
// error is returned so callers surface both the dispatch failure and rollback failure.
func releaseUnstartedClaim(beadID, actor string) error {
	if err := runBDClaimAsActor(actor, "update", beadID, "--status=open", "--assignee="); err != nil {
		return fmt.Errorf("rollback failed (reopen bead %s; advisory claim state left intact): %w", beadID, err)
	}
	var errs []string
	if err := runBDClaimAsActor(actor, "set-state", beadID, "claimed_by=released"); err != nil {
		errs = append(errs, fmt.Sprintf("clear claimed_by for %s: %v", beadID, err))
	}
	if err := runBDClaimAsActor(actor, "set-state", beadID, "claimed_at=0"); err != nil {
		errs = append(errs, fmt.Sprintf("clear claimed_at for %s: %v", beadID, err))
	}
	if len(errs) > 0 {
		return fmt.Errorf("rollback failed (%s)", strings.Join(errs, "; "))
	}
	return nil
}

// resolveDaemonCommand validates and resolves an executable path or PATH name
// without invoking a shell.
func resolveDaemonCommand(name string) (string, error) {
	name = strings.TrimSpace(name)
	if name == "" {
		return "", nil
	}
	if strings.ContainsRune(name, os.PathSeparator) {
		abs, err := filepath.Abs(name)
		if err != nil {
			return "", fmt.Errorf("resolve %q: %w", name, err)
		}
		info, err := os.Stat(abs)
		if err != nil {
			return "", err
		}
		if info.IsDir() {
			return "", fmt.Errorf("%q is a directory", abs)
		}
		if info.Mode()&0o111 == 0 {
			return "", fmt.Errorf("%q is not executable", abs)
		}
		return abs, nil
	}
	path, err := exec.LookPath(name)
	if err != nil {
		return "", fmt.Errorf("%q not found on PATH: %w", name, err)
	}
	return filepath.Abs(path)
}

// killProcessGroup sends sig to every process in pgid, ignoring ESRCH.
func killProcessGroup(pgid int, sig syscall.Signal) {
	if pgid <= 0 {
		return
	}
	_ = syscall.Kill(-pgid, sig)
}

// killProcessGroupAndWait force-kills pgid and waits briefly until no process
// remains in the group (ESRCH) so descendants cannot outlive timeout/shutdown.
func killProcessGroupAndWait(pgid int, maxWait time.Duration) {
	if pgid <= 0 {
		return
	}
	deadline := time.Now().Add(maxWait)
	for {
		_ = syscall.Kill(-pgid, syscall.SIGKILL)
		if err := syscall.Kill(-pgid, 0); errors.Is(err, syscall.ESRCH) {
			return
		}
		if time.Now().After(deadline) {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func processAlive(pid int) bool {
	if pid <= 0 {
		return false
	}
	err := syscall.Kill(pid, 0)
	return err == nil || errors.Is(err, syscall.EPERM)
}

// pendingClaimRecord persists an in-flight claim-to-dispatch handoff so a
// daemon crash or failed rollback can be reconciled on restart.
type pendingClaimRecord struct {
	BeadID         string `json:"bead_id"`
	WorkerThreadID string `json:"worker_thread_id"`
	DaemonPID      int    `json:"daemon_pid"`
	ClaimedAt      int64  `json:"claimed_at"`
}

func pendingClaimPath(logDir, beadID string) string {
	return filepath.Join(logDir, beadID+".pending.json")
}

func writePendingClaim(logDir, beadID, workerThreadID string) (string, error) {
	rec := pendingClaimRecord{
		BeadID:         beadID,
		WorkerThreadID: workerThreadID,
		DaemonPID:      os.Getpid(),
		ClaimedAt:      time.Now().Unix(),
	}
	data, err := json.Marshal(rec)
	if err != nil {
		return "", err
	}
	path := pendingClaimPath(logDir, beadID)
	tmp, err := os.CreateTemp(logDir, ".pending-*.tmp")
	if err != nil {
		return "", err
	}
	tmpPath := tmp.Name()
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		_ = os.Remove(tmpPath)
		return "", err
	}
	if err := tmp.Chmod(0o600); err != nil {
		tmp.Close()
		_ = os.Remove(tmpPath)
		return "", err
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmpPath)
		return "", err
	}
	if err := os.Rename(tmpPath, path); err != nil {
		_ = os.Remove(tmpPath)
		return "", err
	}
	return path, nil
}

type bdTrackerEntry struct {
	ID       string          `json:"id"`
	Status   string          `json:"status"`
	Assignee string          `json:"assignee"`
	Metadata json.RawMessage `json:"metadata"`
}

func threadIDFromMetadata(raw json.RawMessage) string {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return ""
	}
	var obj map[string]any
	if err := json.Unmarshal(trimmed, &obj); err != nil {
		var encoded string
		if err2 := json.Unmarshal(trimmed, &encoded); err2 != nil {
			return ""
		}
		if err3 := json.Unmarshal([]byte(encoded), &obj); err3 != nil {
			return ""
		}
	}
	if v, ok := obj["thread_id"].(string); ok {
		return strings.TrimSpace(v)
	}
	return ""
}

func runBDCapture(args ...string) ([]byte, error) {
	path, err := exec.LookPath("bd")
	if err != nil {
		return nil, fmt.Errorf("bd binary not found on PATH")
	}
	cmd := exec.Command(path, args...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		detail := strings.TrimSpace(stderr.String())
		if detail == "" {
			detail = strings.TrimSpace(string(out))
		}
		if detail != "" {
			return nil, fmt.Errorf("bd %s: %s: %w", strings.Join(args, " "), detail, err)
		}
		return nil, fmt.Errorf("bd %s: %w", strings.Join(args, " "), err)
	}
	return bytes.TrimSpace(out), nil
}

// checkWorkerThreadUnusedInTracker rejects a worker thread ID that already owns
// an in-progress bead in the tracker (surviving daemon restarts).
func checkWorkerThreadUnusedInTracker(workerThreadID string) error {
	out, err := runBDCapture("list", "--status=in_progress", "--limit=0", "--json")
	if err != nil {
		return fmt.Errorf("cannot verify whether worker thread ID %q is already assigned in tracker: %w", workerThreadID, err)
	}
	if len(out) == 0 || string(out) == "null" {
		return nil
	}
	var entries []bdTrackerEntry
	if err := json.Unmarshal(out, &entries); err != nil {
		return fmt.Errorf("cannot parse in-progress tracker entries while checking worker thread ID %q: %w", workerThreadID, err)
	}
	for _, entry := range entries {
		if entry.Assignee == workerThreadID || threadIDFromMetadata(entry.Metadata) == workerThreadID {
			return fmt.Errorf("worker thread ID %q is already assigned to in-progress bead %s in tracker", workerThreadID, entry.ID)
		}
	}
	return nil
}

// reconcilePendingClaims releases any unstarted claim stranded in logDir by a
// prior daemon crash or failed rollback.
func reconcilePendingClaims(logDir string) error {
	matches, err := filepath.Glob(filepath.Join(logDir, "*.pending.json"))
	if err != nil {
		return err
	}
	var errs []error
	for _, path := range matches {
		data, err := os.ReadFile(path)
		if err != nil {
			errs = append(errs, fmt.Errorf("read %s: %w", filepath.Base(path), err))
			continue
		}
		var rec pendingClaimRecord
		if err := json.Unmarshal(data, &rec); err != nil || rec.BeadID == "" || rec.WorkerThreadID == "" {
			errs = append(errs, fmt.Errorf("invalid pending claim record %s", filepath.Base(path)))
			continue
		}
		if rec.DaemonPID != os.Getpid() && processAlive(rec.DaemonPID) {
			continue // another live daemon still owns this handoff window
		}
		out, err := runBDCapture("show", rec.BeadID, "--json")
		if err != nil {
			errs = append(errs, fmt.Errorf("inspect pending claim %s: %w", rec.BeadID, err))
			continue
		}
		var shown []bdTrackerEntry
		if len(out) > 0 {
			if err := json.Unmarshal(out, &shown); err != nil {
				var single bdTrackerEntry
				if err2 := json.Unmarshal(out, &single); err2 != nil {
					errs = append(errs, fmt.Errorf("parse pending claim %s: %w", rec.BeadID, err))
					continue
				}
				shown = []bdTrackerEntry{single}
			}
		}
		stillOwned := false
		for _, entry := range shown {
			if entry.Status == "in_progress" &&
				(entry.Assignee == rec.WorkerThreadID || threadIDFromMetadata(entry.Metadata) == rec.WorkerThreadID) {
				stillOwned = true
				break
			}
		}
		if stillOwned {
			log.Printf("daemon: reconciling stranded unstarted claim for %s (actor %s)", rec.BeadID, rec.WorkerThreadID)
			if err := releaseUnstartedClaim(rec.BeadID, rec.WorkerThreadID); err != nil {
				errs = append(errs, fmt.Errorf("reconcile %s: %w", rec.BeadID, err))
				continue
			}
		}
		_ = os.Remove(path)
	}
	return errors.Join(errs...)
}

// runWorkerThreadCmd executes --worker-thread-cmd directly (no shell) to
// allocate a dedicated worker thread ID for bead before claiming.
func runWorkerThreadCmd(parentCtx context.Context, cfg daemonConfig, bead bdReadyEntry) (string, error) {
	if err := parentCtx.Err(); err != nil {
		return "", fmt.Errorf("worker-thread-cmd cancelled before start: %w", err)
	}
	cmdPath := cfg.WorkerThreadCmd
	if !filepath.IsAbs(cmdPath) {
		var err error
		cmdPath, err = resolveDaemonCommand(cmdPath)
		if err != nil {
			return "", fmt.Errorf("invalid --worker-thread-cmd: %w", err)
		}
	}
	ctx, cancel := context.WithTimeout(parentCtx, workerThreadCmdTimeout)
	defer cancel()

	cleanTitle := sanitizeTitle(bead.Title)
	cmd := exec.CommandContext(ctx, cmdPath,
		"--bead", bead.ID,
		"--project-dir", cfg.ProjectDir,
		"--title", cleanTitle,
	)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error {
		if cmd.Process != nil {
			killProcessGroup(cmd.Process.Pid, syscall.SIGKILL)
		}
		return nil
	}
	cmd.WaitDelay = 250 * time.Millisecond
	if cfg.ProjectDir != "" {
		cmd.Dir = cfg.ProjectDir
	}
	cmd.Env = stripEnvKeys(os.Environ(), "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
	cmd.Env = append(cmd.Env,
		"CLAVAIN_BEAD_ID="+bead.ID,
		"CLAVAIN_PROJECT_DIR="+cfg.ProjectDir,
		"CLAVAIN_BEAD_TITLE="+cleanTitle,
	)
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	if err := cmd.Start(); err != nil {
		return "", fmt.Errorf("worker-thread-cmd %s failed to start: %w", cmdPath, err)
	}
	pgid := cmd.Process.Pid
	err := cmd.Wait()
	if err != nil {
		// Kill the entire process group on any failure (timeout, shutdown cancel,
		// or WaitDelay expiry when a descendant holds stdout/stderr open).
		killProcessGroupAndWait(pgid, 250*time.Millisecond)
		if parentCtx.Err() != nil {
			return "", fmt.Errorf("worker-thread-cmd %s cancelled: %w", cmdPath, parentCtx.Err())
		}
		if ctx.Err() == context.DeadlineExceeded {
			return "", fmt.Errorf("worker-thread-cmd %s timed out after %s", cmdPath, workerThreadCmdTimeout)
		}
		if errors.Is(err, exec.ErrWaitDelay) {
			return "", fmt.Errorf("worker-thread-cmd %s left descendant holding stdio open: %w", cmdPath, err)
		}
		detail := strings.TrimSpace(stderr.String())
		if detail == "" {
			detail = strings.TrimSpace(stdout.String())
		}
		if detail != "" {
			return "", fmt.Errorf("worker-thread-cmd %s failed: %s: %w", cmdPath, detail, err)
		}
		return "", fmt.Errorf("worker-thread-cmd %s failed: %w", cmdPath, err)
	}
	// Even on clean parent exit, ensure no lingering allocator descendants remain.
	killProcessGroupAndWait(pgid, 250*time.Millisecond)
	return stdout.String(), nil
}

// resolveWorkerThreadID obtains a worker thread ID from the test hook or
// --worker-thread-cmd. Without either, live daemon claims remain disabled.
func resolveWorkerThreadID(ctx context.Context, cfg daemonConfig, bead bdReadyEntry) (string, error) {
	if workerThreadIDForBead != nil {
		if err := ctx.Err(); err != nil {
			return "", err
		}
		return workerThreadIDForBead(cfg, bead)
	}
	if cfg.WorkerThreadCmd != "" {
		return runWorkerThreadCmd(ctx, cfg, bead)
	}
	return "", fmt.Errorf("daemon claim path disabled for %s: cannot obtain a worker thread ID before claiming (configure --worker-thread-cmd; a daemon PID or coordinator thread ID is insufficient)", bead.ID)
}

// stripSingleLineEnding removes at most one trailing LF or CRLF.
func stripSingleLineEnding(raw string) string {
	if strings.HasSuffix(raw, "\r\n") {
		return raw[:len(raw)-2]
	}
	if strings.HasSuffix(raw, "\n") {
		return raw[:len(raw)-1]
	}
	return raw
}

// validateWorkerThreadID accepts a single token with at most one trailing line
// ending and rejects padding, extra blank lines, flags, daemon PIDs, or
// inherited coordinator thread IDs before claiming.
func validateWorkerThreadID(beadID, raw string) (string, error) {
	id := stripSingleLineEnding(raw)
	if id == "" {
		return "", fmt.Errorf("daemon claim path disabled for %s: empty worker thread ID", beadID)
	}
	if strings.ContainsAny(id, " \t\r\n\v\f") {
		return "", fmt.Errorf("invalid worker thread ID for %s: expected a single token with at most one trailing line ending", beadID)
	}
	if strings.HasPrefix(id, "-") {
		return "", fmt.Errorf("invalid worker thread ID %q for %s: must not start with '-'", id, beadID)
	}
	if daemonPIDActorPattern.MatchString(id) {
		return "", fmt.Errorf("cannot claim %s with daemon PID identity %q; a dedicated worker thread ID is required", beadID, id)
	}
	if isCoordinatorThreadID(id) {
		return "", fmt.Errorf("cannot claim %s with inherited coordinator thread ID %q; a dedicated worker thread ID is required", beadID, id)
	}
	return id, nil
}

// buildWorkerDispatchCommand constructs the post-claim worker process, using
// --worker-dispatch-cmd when configured or the governed execution-role script.
func buildWorkerDispatchCommand(cfg daemonConfig, bead bdReadyEntry, workerThreadID, promptPath, responsePath, ackPath string) (*exec.Cmd, error) {
	if cfg.WorkerDispatchCmd != "" {
		cmdPath := cfg.WorkerDispatchCmd
		if !filepath.IsAbs(cmdPath) {
			var err error
			cmdPath, err = resolveDaemonCommand(cmdPath)
			if err != nil {
				return nil, fmt.Errorf("invalid --worker-dispatch-cmd: %w", err)
			}
		}
		cmd := exec.Command(cmdPath,
			"--thread-id", workerThreadID,
			"--bead", bead.ID,
			"--project-dir", cfg.ProjectDir,
			"--prompt-file", promptPath,
			"--output", responsePath,
			"--ack-file", ackPath,
		)
		cmd.Dir = cfg.ProjectDir
		return cmd, nil
	}
	script, err := reviewDispatchScript()
	if err != nil {
		return nil, err
	}
	return governedReviewCommand(script, cfg.ProjectDir, promptPath, responsePath, bead.ID, "routine-execution"), nil
}

func dispatchAckMatches(ackPath, workerThreadID string) bool {
	data, err := os.ReadFile(ackPath)
	if err != nil {
		return false
	}
	return stripSingleLineEnding(string(data)) == workerThreadID
}

// waitForDispatchStartAck waits for --worker-dispatch-cmd to write its worker
// thread ID to ackPath before treating the worker as started.
func waitForDispatchStartAck(ctx context.Context, ackPath, workerThreadID string, pgid int, waitDone <-chan struct{}, info *agentInfo) error {
	if dispatchAckMatches(ackPath, workerThreadID) {
		return nil
	}
	timer := time.NewTimer(workerDispatchStartTimeout)
	defer timer.Stop()
	ticker := time.NewTicker(10 * time.Millisecond)
	defer ticker.Stop()

	for {
		select {
		case <-waitDone:
			_, exitCode := info.status()
			if exitCode == 0 && dispatchAckMatches(ackPath, workerThreadID) {
				return nil
			}
			killProcessGroupAndWait(pgid, 250*time.Millisecond)
			if exitCode != 0 {
				return fmt.Errorf("dispatch hook exited with code %d before acknowledging worker start", exitCode)
			}
			return fmt.Errorf("dispatch hook exited without acknowledging worker start in %s", filepath.Base(ackPath))
		case <-ticker.C:
			if dispatchAckMatches(ackPath, workerThreadID) {
				return nil
			}
		case <-timer.C:
			if dispatchAckMatches(ackPath, workerThreadID) {
				return nil
			}
			killProcessGroupAndWait(pgid, 250*time.Millisecond)
			<-waitDone
			if dispatchAckMatches(ackPath, workerThreadID) {
				return nil
			}
			return fmt.Errorf("dispatch hook timed out after %s without acknowledging worker start", workerDispatchStartTimeout)
		case <-ctx.Done():
			killProcessGroupAndWait(pgid, 250*time.Millisecond)
			<-waitDone
			if dispatchAckMatches(ackPath, workerThreadID) {
				return nil
			}
			return fmt.Errorf("daemon shutting down before dispatch hook acknowledged worker start: %w", ctx.Err())
		}
	}
}

// spawnAgent obtains a worker thread ID, claims a bead as that actor, and
// dispatches the worker only after the claim succeeds.
func spawnAgent(state *daemonState, cfg daemonConfig, bead bdReadyEntry, logDir string) error {
	return spawnAgentContext(context.Background(), state, cfg, bead, logDir)
}

func spawnAgentContext(ctx context.Context, state *daemonState, cfg daemonConfig, bead bdReadyEntry, logDir string) error {
	if state.isShutdown() || ctx.Err() != nil {
		return fmt.Errorf("daemon shutting down before allocating worker thread for %s: %w", bead.ID, context.Canceled)
	}

	rawThreadID, err := resolveWorkerThreadID(ctx, cfg, bead)
	if err != nil {
		return err
	}
	workerThreadID, err := validateWorkerThreadID(bead.ID, rawThreadID)
	if err != nil {
		return err
	}

	// Recheck shutdown before claiming so SIGTERM during allocation never claims.
	if state.isShutdown() || ctx.Err() != nil {
		return fmt.Errorf("daemon shutting down before claiming %s: %w", bead.ID, context.Canceled)
	}

	// Reject duplicate worker thread IDs across both active workers and tracker state.
	if existingBead, ok := state.reserveWorkerThread(workerThreadID, bead.ID); !ok {
		return fmt.Errorf("worker thread ID %q is already active for bead %s", workerThreadID, existingBead)
	}
	releaseReservation := true
	defer func() {
		if releaseReservation {
			state.releaseWorkerThread(workerThreadID)
		}
	}()
	if err := checkWorkerThreadUnusedInTracker(workerThreadID); err != nil {
		return err
	}

	// Persist pending claim handoff before claiming so crash recovery can
	// reconcile a claim stranded between `bd --claim` and worker start.
	pendingPath, err := writePendingClaim(logDir, bead.ID, workerThreadID)
	if err != nil {
		return fmt.Errorf("record pending claim for %s: %w", bead.ID, err)
	}

	// Claim the bead explicitly as the worker thread actor before dispatching.
	if err := runBDClaimAsActor(workerThreadID, "update", bead.ID, "--claim"); err != nil {
		_ = os.Remove(pendingPath)
		return fmt.Errorf("claim failed for %s (actor %s): %w", bead.ID, workerThreadID, err)
	}

	rollbackUnstarted := func(cause error) error {
		rbErr := releaseUnstartedClaim(bead.ID, workerThreadID)
		if rbErr != nil {
			// Keep pendingPath on disk so a subsequent restart can retry recovery.
			return fmt.Errorf("%w; %v", cause, rbErr)
		}
		_ = os.Remove(pendingPath)
		return cause
	}

	// Write claim identity using the worker thread ID (not daemon PID).
	_ = runBDClaimAsActor(workerThreadID, "set-state", bead.ID, fmt.Sprintf("claimed_by=%s", workerThreadID))
	_ = runBDClaimAsActor(workerThreadID, "set-state", bead.ID, fmt.Sprintf("claimed_at=%d", time.Now().Unix()))

	// Recheck shutdown after claiming so SIGTERM never launches a new worker.
	if state.isShutdown() || ctx.Err() != nil {
		return rollbackUnstarted(fmt.Errorf("daemon shutting down before dispatching %s: %w", bead.ID, context.Canceled))
	}

	prompt := fmt.Sprintf("Read project guidance and Beads work %s in this project. Execute its approved scope through Clavain's workflow and required checks. Preserve blockers and human approval gates.", bead.ID)
	promptPath := filepath.Join(logDir, bead.ID+".prompt.md")
	responsePath := filepath.Join(logDir, bead.ID+".response.md")
	ackPath := filepath.Join(logDir, fmt.Sprintf("%s.%d.ack", bead.ID, time.Now().UnixNano()))
	_ = os.Remove(ackPath)
	defer os.Remove(ackPath)

	if err := os.WriteFile(promptPath, []byte(prompt), 0600); err != nil {
		return rollbackUnstarted(err)
	}
	cmd, err := buildWorkerDispatchCommand(cfg, bead, workerThreadID, promptPath, responsePath, ackPath)
	if err != nil {
		return rollbackUnstarted(err)
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}

	// Clear nested Claude Code markers, inherited coordinator thread IDs, and
	// inherited bd actor overrides so the worker never claims as the wrong actor.
	cmd.Env = stripEnvKeys(os.Environ(),
		"CLAUDECODE",
		"CLAUDE_CODE_ENTRYPOINT",
		"T3CODE_THREAD_ID",
		"BB_THREAD_ID",
		"BD_ACTOR",
		"BEADS_ACTOR",
	)
	cmd.Env = append(cmd.Env,
		"CLAVAIN_BEAD_ID="+bead.ID,
		"CLAVAIN_WORKER_THREAD_ID="+workerThreadID,
		"CLAVAIN_PROJECT_DIR="+cfg.ProjectDir,
		"CLAVAIN_PROMPT_FILE="+promptPath,
		"CLAVAIN_OUTPUT_FILE="+responsePath,
	)
	if cfg.WorkerDispatchCmd != "" {
		cmd.Env = append(cmd.Env, "CLAVAIN_WORKER_ACK_FILE="+ackPath)
	}

	// Set up log file
	logFile := filepath.Join(logDir, fmt.Sprintf("%s.log", bead.ID))
	f, err := os.OpenFile(logFile, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return rollbackUnstarted(fmt.Errorf("cannot create log file: %w", err))
	}

	fmt.Fprintf(f, "\n=== Daemon dispatch: %s (thread %s) at %s ===\n", bead.ID, workerThreadID, time.Now().Format(time.RFC3339))
	cmd.Stdout = f
	cmd.Stderr = f

	if err := cmd.Start(); err != nil {
		f.Close()
		return rollbackUnstarted(fmt.Errorf("start failed: %w", err))
	}

	pgid := cmd.Process.Pid
	info := &agentInfo{
		BeadID:         bead.ID,
		Title:          bead.Title,
		WorkerThreadID: workerThreadID,
		PGID:           pgid,
		Cmd:            cmd,
		StartTime:      time.Now(),
		LogFile:        logFile,
	}

	// Wait for completion in background and publish exit status safely.
	waitDone := make(chan struct{})
	go func() {
		defer close(waitDone)
		err := cmd.Wait()
		code := 0
		if err != nil {
			if exitErr, ok := err.(*exec.ExitError); ok {
				code = exitErr.ExitCode()
			} else {
				code = -1
			}
		} else if cmd.ProcessState != nil {
			code = cmd.ProcessState.ExitCode()
		}
		f.Close()
		info.markExited(code)
	}()

	// Custom dispatch hooks must acknowledge that the worker actually started
	// before the claim is handed off; otherwise roll back the unstarted claim.
	if cfg.WorkerDispatchCmd != "" {
		if err := waitForDispatchStartAck(ctx, ackPath, workerThreadID, pgid, waitDone, info); err != nil {
			return rollbackUnstarted(err)
		}
	}

	_ = os.Remove(pendingPath)
	releaseReservation = false
	state.addAgent(bead.ID, info)

	log.Printf("daemon: dispatched %s — %s (thread %s, PID %d, log: %s)",
		bead.ID, sanitizeTitle(bead.Title), workerThreadID, pgid, logFile)

	return nil
}

// releaseClaim releases a bead claim by setting sentinel values.
func releaseClaim(beadID string) {
	_, _ = runBD("set-state", beadID, "claimed_by=released")
	_, _ = runBD("set-state", beadID, "claimed_at=0")
}

// reapCompleted checks for finished agents and removes them from active state.
func reapCompleted(state *daemonState, cfg daemonConfig) {
	for _, agent := range state.allAgents() {
		if exited, exitCode := agent.status(); exited {
			duration := time.Since(agent.StartTime).Round(time.Second)
			if exitCode == 0 {
				log.Printf("daemon: completed %s — %s (exit=0, duration=%s)",
					agent.BeadID, sanitizeTitle(agent.Title), duration)
			} else {
				log.Printf("daemon: failed %s — %s (exit=%d, duration=%s)",
					agent.BeadID, sanitizeTitle(agent.Title), exitCode, duration)
				state.recordFailure()
			}
			releaseClaim(agent.BeadID)
			state.removeAgent(agent.BeadID)
		}
	}
}

// waitForAgents blocks until all agents complete or timeout expires.
// timeout=0 means wait indefinitely.
func waitForAgents(state *daemonState, timeout time.Duration) {
	deadline := time.Time{}
	if timeout > 0 {
		deadline = time.Now().Add(timeout)
	}

	for state.activeCount() > 0 {
		if !deadline.IsZero() && time.Now().After(deadline) {
			return
		}
		time.Sleep(50 * time.Millisecond)
		reapCompleted(state, daemonConfig{})
	}
}

// shutdownAgents gracefully stops all running agents and their process groups.
func shutdownAgents(state *daemonState) {
	agents := state.allAgents()
	if len(agents) == 0 {
		return
	}

	log.Printf("daemon: shutting down %d agent(s)...", len(agents))

	// Send SIGTERM to each agent's process group so hook descendants terminate too.
	for _, a := range agents {
		if a.PGID > 0 {
			killProcessGroup(a.PGID, syscall.SIGTERM)
		} else if exited, _ := a.status(); !exited && a.Cmd.Process != nil {
			_ = a.Cmd.Process.Signal(syscall.SIGTERM)
		}
	}

	// Wait up to shutdownGraceTimeout for graceful exit.
	waitForAgents(state, shutdownGraceTimeout)

	// Kill any remaining active agents and any surviving process-group descendants.
	for _, a := range state.allAgents() {
		if a.PGID > 0 {
			log.Printf("daemon: killing %s (PGID %d) — did not exit gracefully",
				a.BeadID, a.PGID)
			killProcessGroupAndWait(a.PGID, 250*time.Millisecond)
		} else if exited, _ := a.status(); !exited && a.Cmd.Process != nil {
			log.Printf("daemon: killing %s (PID %d) — did not exit gracefully",
				a.BeadID, a.Cmd.Process.Pid)
			_ = a.Cmd.Process.Kill()
		}
		releaseClaim(a.BeadID)
		state.removeAgent(a.BeadID)
	}
	for _, a := range agents {
		if a.PGID > 0 {
			killProcessGroupAndWait(a.PGID, 250*time.Millisecond)
		}
	}
}
