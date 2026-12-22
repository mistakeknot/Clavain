package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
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
	"unicode"
	"unicode/utf8"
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

var daemonPIDActorPattern = regexp.MustCompile(`^(daemon-)?[0-9]+$`)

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
}

type daemonResult struct {
	beadID string
	err    error
}

// daemonState holds the daemon's runtime state.
type daemonState struct {
	claimDir string
	mu       sync.Mutex
	active   map[string]*agentInfo // bead ID → agent
	finished chan daemonResult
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
}

func (s *daemonState) removeAgent(bead string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	delete(s.active, bead)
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

	state := &daemonState{finished: make(chan daemonResult)}
	if !cfg.DryRun {
		lock, err := lockDaemonTracker()
		if err != nil {
			return fmt.Errorf("daemon: cannot lock tracker: %w", err)
		}
		defer lock.Close()
		// Keep records with the resolved workspace so a restart from a
		// different project sees them too. Also report legacy local records.
		state.claimDir = filepath.Join(filepath.Dir(lock.Name()), ".clavain", "daemon")
		if err := os.MkdirAll(state.claimDir, 0700); err != nil {
			return err
		}
		if err := reportPendingClaims(state.claimDir); err != nil {
			return err
		}
		if state.claimDir != logDir {
			if err := reportPendingClaims(logDir); err != nil {
				return err
			}
		}
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()

	mode := "continuous"
	if cfg.Once {
		mode = "one-shot"
	}
	if cfg.DryRun {
		mode += " (dry-run)"
	}
	log.Printf("daemon: started (%s, poll=%s, max=%d, complexity≤%d, priority≤P%d)",
		mode, cfg.PollInterval, cfg.MaxConcurrent, cfg.MaxComplexity, cfg.MinPriority)

	// Only this loop admits new claims. Workers send one result after their
	// whole process group is gone and the handoff record has been finalized.
	var failure error
	collect := func(result daemonResult) {
		state.removeAgent(result.beadID)
		failure = errors.Join(failure, result.err)
	}
	for ctx.Err() == nil && failure == nil {
		slots := cfg.MaxConcurrent - state.activeCount()
		if slots > 0 {
			beads, err := pollEligible(state, cfg)
			if err != nil {
				failure = fmt.Errorf("daemon: poll: %w", err)
				break
			}
			for _, b := range beads[:min(slots, len(beads))] {
				if ctx.Err() != nil {
					break
				}
				if cfg.DryRun {
					log.Printf("daemon: [dry-run] would dispatch %s — %s (P%d)", b.ID, b.Title, b.Priority)
				} else if err := spawnAgentContext(ctx, state, cfg, b, logDir); err != nil {
					failure = fmt.Errorf("daemon: spawn %s: %w", b.ID, err)
					break
				}
			}
		}
		if cfg.Once || failure != nil {
			break
		}
		select {
		case <-ctx.Done():
		case result := <-state.finished:
			collect(result)
		case <-time.After(cfg.PollInterval):
		}
	}
	// Signal cancellation reaches every worker, including during --once.
	// An unrelated dispatch error stops admission but lets started work finish.
	for state.activeCount() > 0 {
		collect(<-state.finished)
	}
	return failure
}

func lockDaemonTracker() (*os.File, error) {
	// bd where follows redirects and workspace overrides across project roots.
	out, err := runBDCapture("where", "--json")
	if err != nil {
		return nil, err
	}
	var where struct {
		Path string `json:"path"`
	}
	if json.Unmarshal(out, &where) != nil || !filepath.IsAbs(where.Path) {
		return nil, errors.New("bd where --json returned no absolute tracker path")
	}
	// Lock the directory inode itself so there is no stale lockfile to remove.
	path, err := filepath.EvalSymlinks(where.Path)
	if err != nil {
		return nil, err
	}
	dir, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(dir.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		dir.Close()
		return nil, fmt.Errorf("exclusive daemon lock on %s (only one live daemon per tracker): %w", where.Path, err)
	}
	return dir, nil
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
	workerThreadCmd := fs.String("worker-thread-cmd", "", "required for live claims, prints one dedicated ID within 30s (one daemon per tracker, cross-host daemons unsupported)")
	workerDispatchCmd := fs.String("worker-dispatch-cmd", "", "foreground worker after claim, write the thread ID to --ack-file on start and stay in the group (group killed on exit or shutdown)")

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

// A metadata thread ID may outlive a reassignment. Only the current
// assignee and status from a fresh show can authorize rollback.
func ownsClaim(beadID, actor string) (bool, error) {
	out, err := runBDCapture("show", beadID, "--json")
	if err != nil {
		return false, err
	}
	var entries []bdTrackerEntry
	if len(out) > 0 && out[0] == '{' {
		out = append(append([]byte{'['}, out...), ']')
	}
	if err := json.Unmarshal(out, &entries); err != nil {
		return false, err
	}
	if len(entries) != 1 || entries[0].ID != beadID {
		return false, fmt.Errorf("cannot confirm ownership of %s", beadID)
	}
	return entries[0].Status == "in_progress" && entries[0].Assignee == actor, nil
}

func releaseUnstartedClaim(beadID, actor string) error {
	owned, err := ownsClaim(beadID, actor)
	if err != nil {
		return fmt.Errorf("rollback failed: %w", err)
	}
	if !owned {
		return fmt.Errorf("rollback refused: %s is no longer in progress under %s", beadID, actor)
	}
	if err := runBDClaimAsActor(actor, "update", beadID, "--status=open", "--assignee="); err != nil {
		return fmt.Errorf("rollback failed (reopen bead %s; advisory claim state left intact): %w", beadID, err)
	}
	if err := clearAdvisory(beadID, actor); err != nil {
		return fmt.Errorf("rollback failed: %w", err)
	}
	return nil
}

func clearAdvisory(beadID, actor string) error {
	return errors.Join(
		runBDClaimAsActor(actor, "set-state", beadID, "claimed_by=released"),
		runBDClaimAsActor(actor, "set-state", beadID, "claimed_at=0"))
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

// A pending record is evidence for an operator, never permission to reopen.
type pendingClaimRecord struct {
	BeadID         string `json:"bead_id"`
	WorkerThreadID string `json:"worker_thread_id"`
}

func pendingClaimPath(logDir, beadID string) string {
	return filepath.Join(logDir, beadID+".pending.json")
}

func writePendingClaim(logDir, beadID, workerThreadID string) (string, error) {
	rec := pendingClaimRecord{
		BeadID:         beadID,
		WorkerThreadID: workerThreadID,
	}
	data, err := json.Marshal(rec)
	if err != nil {
		return "", err
	}
	path := pendingClaimPath(logDir, beadID)
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return "", err
	}
	_, err = f.Write(data)
	if err = errors.Join(err, f.Close()); err != nil {
		return "", err
	}
	return path, nil
}

var plainDaemonArg = regexp.MustCompile(`^[a-zA-Z0-9_./:@+-]+$`)

func recoveryMessage(path, bead, actor string) error {
	quote := func(s string) string {
		if plainDaemonArg.MatchString(s) {
			return s
		}
		return shellReviewQuote(s)
	}
	return fmt.Errorf("pending claim %s\nInspect bd show %s and check for a live worker. Only if unstarted and still in_progress under %s, run\n  bd --actor %s update %s --status=open --assignee=\nRemove the record after resolving it.", path, quote(bead), quote(actor), quote(actor), quote(bead))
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

func reportPendingClaims(logDir string) error {
	files, err := os.ReadDir(logDir)
	if err != nil {
		return err
	}
	var problems []error
	for _, file := range files {
		if !strings.HasSuffix(file.Name(), ".pending.json") {
			continue
		}
		path := filepath.Join(logDir, file.Name())
		data, err := os.ReadFile(path)
		var rec pendingClaimRecord
		if err != nil || json.Unmarshal(data, &rec) != nil || rec.BeadID == "" || rec.WorkerThreadID == "" {
			problems = append(problems, fmt.Errorf("inspect unreadable pending claim %s", path))
			continue
		}
		problems = append(problems, recoveryMessage(path, rec.BeadID, rec.WorkerThreadID))
	}
	return errors.Join(problems...)
}

// Observe the leader without reaping it. Only finishGroup calls Wait, so
// the kernel cannot reuse this process group ID before the final signal.
func leaderExit(cmd *exec.Cmd) <-chan error {
	exited := make(chan error, 1)
	go func() { exited <- waitDaemonLeader(cmd.Process.Pid) }()
	return exited
}

// Hooks must stay in the foreground and keep descendants in their group.
// Kill stragglers even on normal leader exit. After Wait only probe for
// disappearance. If we cannot confirm it, retain the claim and markers.
func finishGroup(cmd *exec.Cmd) error {
	pgid := cmd.Process.Pid
	killErr := syscall.Kill(-pgid, syscall.SIGKILL)
	if errors.Is(killErr, syscall.ESRCH) {
		killErr = nil
	}
	err := cmd.Wait()
	// The caller interprets the leader exit status.
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		err = nil
	}
	deadline := time.Now().Add(time.Second)
	for !errors.Is(syscall.Kill(-pgid, 0), syscall.ESRCH) {
		if time.Now().After(deadline) {
			return fmt.Errorf("cannot confirm exit of process group %d", pgid)
		}
		time.Sleep(5 * time.Millisecond)
	}
	return errors.Join(killErr, err)
}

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
	cmd := exec.Command(cmdPath,
		"--bead", bead.ID,
		"--project-dir", cfg.ProjectDir,
		"--title", cleanTitle,
	)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if cfg.ProjectDir != "" {
		cmd.Dir = cfg.ProjectDir
	}
	cmd.Env = stripEnvKeys(os.Environ(), "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
	cmd.Env = append(cmd.Env,
		"CLAVAIN_BEAD_ID="+bead.ID,
		"CLAVAIN_PROJECT_DIR="+cfg.ProjectDir,
		"CLAVAIN_BEAD_TITLE="+cleanTitle,
	)
	// Read both streams concurrently. A successful allocator must close its
	// output on exit, even if it left a descendant holding the pipes.
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return "", err
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		return "", err
	}
	if err := cmd.Start(); err != nil {
		return "", fmt.Errorf("worker-thread-cmd %s failed to start: %w", cmdPath, err)
	}
	var out, detail bytes.Buffer
	drained := make(chan error, 2)
	go func() { _, err := io.Copy(&out, stdout); drained <- err }()
	go func() { _, err := io.Copy(&detail, stderr); drained <- err }()
	var cause error
	select {
	case cause = <-leaderExit(cmd):
	case <-ctx.Done():
		cause = ctx.Err()
	}
	// Bound the drain even if a child inherited a pipe.
	timer := time.NewTimer(250 * time.Millisecond)
	defer timer.Stop()
	for n := 0; n < 2; n++ {
		if cause == nil {
			select {
			case cause = <-drained:
				continue
			case <-timer.C:
				cause = errors.New("allocator descendant holding stdio open")
			case <-ctx.Done():
				cause = ctx.Err()
			}
		}
		stdout.Close()
		stderr.Close()
		<-drained
	}
	if err := finishGroup(cmd); err != nil {
		return "", err
	}
	if ctx.Err() == context.DeadlineExceeded {
		return "", fmt.Errorf("worker-thread-cmd %s timed out after %s", cmdPath, workerThreadCmdTimeout)
	}
	if cause != nil {
		return "", fmt.Errorf("worker-thread-cmd %s: %w", cmdPath, cause)
	}
	if !cmd.ProcessState.Success() {
		return "", fmt.Errorf("worker-thread-cmd %s failed: %s: %s", cmdPath, cmd.ProcessState, strings.TrimSpace(detail.String()))
	}
	return out.String(), nil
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
	if !utf8.ValidString(id) || strings.IndexFunc(id, unicode.IsSpace) >= 0 || strings.ContainsRune(id, 0) {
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

// Acknowledgement is sticky. Check again after the group has stopped so a
// fast nonzero exit cannot race the last write. Only a normal, unacknowledged
// hook exit is proof of non-start. The default dispatcher has no ack protocol.
func monitorDispatch(ctx context.Context, cmd *exec.Cmd, ackPath, actor string) (unstarted bool, err error) {
	exited := leaderExit(cmd)
	var ticks <-chan time.Time
	var timeout <-chan time.Time
	if ackPath != "" {
		ticker := time.NewTicker(10 * time.Millisecond)
		defer ticker.Stop()
		ticks = ticker.C
		timer := time.NewTimer(workerDispatchStartTimeout)
		defer timer.Stop()
		timeout = timer.C
	}
	acknowledged := false
	checkAck := func() error {
		data, err := os.ReadFile(ackPath)
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		if err != nil {
			return err
		}
		if stripSingleLineEnding(string(data)) == actor {
			acknowledged = true
			ticks, timeout = nil, nil
		}
		return nil
	}
wait:
	for {
		select {
		case err = <-exited:
			break wait
		case <-ctx.Done():
			err = ctx.Err()
			break wait
		case <-ticks:
			if err = checkAck(); err != nil {
				break wait
			}
		case <-timeout:
			err = checkAck()
			if err != nil {
				break wait
			}
			if !acknowledged {
				err = fmt.Errorf("dispatch hook timed out after %s", workerDispatchStartTimeout)
				break wait
			}
		}
	}
	if err = errors.Join(err, finishGroup(cmd)); err != nil {
		return false, err
	}
	code := cmd.ProcessState.ExitCode()
	if code < 0 {
		return false, fmt.Errorf("dispatch interrupted: %s", cmd.ProcessState)
	}
	if ackPath != "" && !acknowledged {
		if err := checkAck(); err != nil {
			return false, err
		}
		if !acknowledged {
			return true, fmt.Errorf("dispatch hook exited with code %d without acknowledging worker start", code)
		}
	}
	if code != 0 {
		return false, fmt.Errorf("dispatch exited with code %d", code)
	}
	return false, nil
}

// spawnAgentContext obtains a worker thread ID, claims a bead as that actor, and
// dispatches the worker only after the claim succeeds.
func spawnAgentContext(ctx context.Context, state *daemonState, cfg daemonConfig, bead bdReadyEntry, logDir string) error {
	if ctx.Err() != nil {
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

	for _, active := range state.allAgents() {
		if active.WorkerThreadID == workerThreadID {
			return fmt.Errorf("worker thread ID %q is already active for bead %s", workerThreadID, active.BeadID)
		}
	}
	if err := checkWorkerThreadUnusedInTracker(workerThreadID); err != nil {
		return err
	}

	pendingPath, err := writePendingClaim(state.claimDir, bead.ID, workerThreadID)
	if err != nil {
		return fmt.Errorf("record pending claim for %s: %w", bead.ID, err)
	}
	retain := func(cause error) error {
		return errors.Join(cause, recoveryMessage(pendingPath, bead.ID, workerThreadID))
	}
	rollbackUnstarted := func(cause error) error {
		if err := releaseUnstartedClaim(bead.ID, workerThreadID); err != nil {
			return retain(errors.Join(cause, err))
		}
		return errors.Join(cause, os.Remove(pendingPath))
	}
	// The tracker lookup and record creation may both have blocked.
	if err := ctx.Err(); err != nil {
		return errors.Join(err, os.Remove(pendingPath))
	}
	if err := runBDClaimAsActor(workerThreadID, "update", bead.ID, "--claim"); err != nil {
		// A failed response does not prove the tracker did not commit.
		return retain(fmt.Errorf("claim failed for %s: %w", bead.ID, err))
	}
	for _, marker := range []string{"claimed_by=" + workerThreadID, fmt.Sprintf("claimed_at=%d", time.Now().Unix())} {
		if err := ctx.Err(); err != nil {
			return rollbackUnstarted(err)
		}
		if err := runBDClaimAsActor(workerThreadID, "set-state", bead.ID, marker); err != nil {
			return rollbackUnstarted(err)
		}
	}

	prompt := fmt.Sprintf("Read project guidance and Beads work %s in this project. Execute its approved scope through Clavain's workflow and required checks. Preserve blockers and human approval gates.", bead.ID)
	promptPath := filepath.Join(logDir, bead.ID+".prompt.md")
	responsePath := filepath.Join(logDir, bead.ID+".response.md")
	ackPath := ""
	if cfg.WorkerDispatchCmd != "" {
		ackPath = filepath.Join(logDir, fmt.Sprintf("%s.%d.ack", bead.ID, time.Now().UnixNano()))
	}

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

	defer f.Close()
	if err := ctx.Err(); err != nil {
		return rollbackUnstarted(err)
	}
	if err := cmd.Start(); err != nil {
		return rollbackUnstarted(fmt.Errorf("start failed: %w", err))
	}
	state.addAgent(bead.ID, &agentInfo{BeadID: bead.ID, Title: bead.Title, WorkerThreadID: workerThreadID})
	log.Printf("daemon: dispatching %s — %s (thread %s, PID %d, log: %s)", bead.ID, sanitizeTitle(bead.Title), workerThreadID, cmd.Process.Pid, logFile)
	go func() {
		unstarted, err := monitorDispatch(ctx, cmd, ackPath, workerThreadID)
		switch {
		case unstarted:
			err = rollbackUnstarted(err)
		case err != nil:
			err = retain(fmt.Errorf("worker %s (log %s): %w", bead.ID, logFile, err))
		default:
			// A worker can close or hand off its own bead. Never clear a new
			// owner's markers on completion.
			owned, showErr := ownsClaim(bead.ID, workerThreadID)
			err = showErr
			if owned {
				err = clearAdvisory(bead.ID, workerThreadID)
			}
			if err == nil {
				err = os.Remove(pendingPath)
			}
			if err != nil {
				err = retain(err)
			}
		}
		if ackPath != "" && err == nil {
			_ = os.Remove(ackPath)
		}
		state.finished <- daemonResult{bead.ID, err}
	}()
	return nil
}
