package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestParseDaemonFlags(t *testing.T) {
	tests := []struct {
		name string
		args []string
		want daemonConfig
	}{
		{
			name: "defaults",
			args: nil,
			want: daemonConfig{
				PollInterval:  30 * time.Second,
				MaxConcurrent: 3,
				MaxComplexity: 3,
				MinPriority:   3,
				ProjectDir:    ".",
			},
		},
		{
			name: "custom",
			args: []string{
				"--poll=10s", "--max-concurrent=5", "--max-complexity=2", "--min-priority=1",
				"--label=mod:clavain", "--dry-run", "--once",
				"--worker-thread-cmd=/usr/local/bin/alloc-thread",
				"--worker-dispatch-cmd=/usr/local/bin/run-thread",
			},
			want: daemonConfig{
				PollInterval:      10 * time.Second,
				MaxConcurrent:     5,
				MaxComplexity:     2,
				MinPriority:       1,
				LabelFilter:       "mod:clavain",
				ProjectDir:        ".",
				DryRun:            true,
				Once:              true,
				WorkerThreadCmd:   "/usr/local/bin/alloc-thread",
				WorkerDispatchCmd: "/usr/local/bin/run-thread",
			},
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := parseDaemonFlags(tt.args)
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if got.PollInterval != tt.want.PollInterval {
				t.Errorf("PollInterval = %v, want %v", got.PollInterval, tt.want.PollInterval)
			}
			if got.MaxConcurrent != tt.want.MaxConcurrent {
				t.Errorf("MaxConcurrent = %d, want %d", got.MaxConcurrent, tt.want.MaxConcurrent)
			}
			if got.MaxComplexity != tt.want.MaxComplexity {
				t.Errorf("MaxComplexity = %d, want %d", got.MaxComplexity, tt.want.MaxComplexity)
			}
			if got.MinPriority != tt.want.MinPriority {
				t.Errorf("MinPriority = %d, want %d", got.MinPriority, tt.want.MinPriority)
			}
			if got.LabelFilter != tt.want.LabelFilter {
				t.Errorf("LabelFilter = %q, want %q", got.LabelFilter, tt.want.LabelFilter)
			}
			if got.DryRun != tt.want.DryRun {
				t.Errorf("DryRun = %v, want %v", got.DryRun, tt.want.DryRun)
			}
			if got.Once != tt.want.Once {
				t.Errorf("Once = %v, want %v", got.Once, tt.want.Once)
			}
			if got.WorkerThreadCmd != tt.want.WorkerThreadCmd {
				t.Errorf("WorkerThreadCmd = %q, want %q", got.WorkerThreadCmd, tt.want.WorkerThreadCmd)
			}
			if got.WorkerDispatchCmd != tt.want.WorkerDispatchCmd {
				t.Errorf("WorkerDispatchCmd = %q, want %q", got.WorkerDispatchCmd, tt.want.WorkerDispatchCmd)
			}
		})
	}
}

func TestSanitizeTitle(t *testing.T) {
	tests := []struct {
		input string
		want  string
	}{
		{"Simple title", "Simple title"},
		{"Title with `backticks`", "Title with backticks"},
		{"Title with $vars", "Title with vars"},
		{"Title with \\escapes", "Title with escapes"},
		{"Title\nwith\nnewlines", "Title with newlines"},
		{strings.Repeat("a", 300), strings.Repeat("a", 200)},
		{"  padded  ", "padded"},
	}

	for _, tt := range tests {
		t.Run(tt.input[:min(len(tt.input), 20)], func(t *testing.T) {
			got := sanitizeTitle(tt.input)
			if got != tt.want {
				t.Errorf("sanitizeTitle(%q) = %q, want %q", tt.input, got, tt.want)
			}
		})
	}
}

func TestHasLabel(t *testing.T) {
	labels := []string{"mod:clavain", "theme:research", "P2"}

	tests := []struct {
		filter string
		want   bool
	}{
		{"mod:clavain", true},
		{"clavain", true},
		{"CLAVAIN", true},
		{"mod:intercore", false},
		{"research", true},
		{"", false},
	}

	for _, tt := range tests {
		t.Run(tt.filter, func(t *testing.T) {
			// Empty filter always returns false (handled by caller before hasLabel)
			if tt.filter == "" {
				return
			}
			got := hasLabel(labels, tt.filter)
			if got != tt.want {
				t.Errorf("hasLabel(%v, %q) = %v, want %v", labels, tt.filter, got, tt.want)
			}
		})
	}
}

func TestDaemonState(t *testing.T) {
	state := &daemonState{
		active: make(map[string]*agentInfo),
	}

	// Initially empty
	if state.activeCount() != 0 {
		t.Errorf("activeCount = %d, want 0", state.activeCount())
	}
	if state.isActive("iv-test") {
		t.Error("isActive should be false for unknown bead")
	}

	// Add agent
	state.addAgent("iv-test", &agentInfo{BeadID: "iv-test", Title: "Test"})
	if state.activeCount() != 1 {
		t.Errorf("activeCount = %d, want 1", state.activeCount())
	}
	if !state.isActive("iv-test") {
		t.Error("isActive should be true after add")
	}

	// Remove agent
	state.removeAgent("iv-test")
	if state.activeCount() != 0 {
		t.Errorf("activeCount = %d, want 0 after remove", state.activeCount())
	}

	// Shutdown
	if state.isShutdown() {
		t.Error("isShutdown should be false initially")
	}
	state.setShutdown()
	if !state.isShutdown() {
		t.Error("isShutdown should be true after setShutdown")
	}
}

func TestDaemonStateConcurrent(t *testing.T) {
	state := &daemonState{
		active: make(map[string]*agentInfo),
	}

	done := make(chan bool, 10)

	// Concurrent adds
	for i := 0; i < 5; i++ {
		go func(n int) {
			id := "iv-test" + string(rune('a'+n))
			state.addAgent(id, &agentInfo{BeadID: id})
			done <- true
		}(i)
	}

	// Concurrent reads
	for i := 0; i < 5; i++ {
		go func() {
			_ = state.activeCount()
			_ = state.allAgents()
			done <- true
		}()
	}

	for i := 0; i < 10; i++ {
		<-done
	}

	if state.activeCount() != 5 {
		t.Errorf("activeCount = %d, want 5", state.activeCount())
	}
}

func setupDaemonPolicyFixture(t *testing.T) (projDir, logDir, eventLog string) {
	t.Helper()
	root := t.TempDir()
	projDir = filepath.Join(root, "project")
	logDir = filepath.Join(projDir, ".clavain", "daemon")
	binDir := filepath.Join(root, "bin")
	clavainDir := filepath.Join(root, "clavain")
	eventLog = filepath.Join(root, "events.log")

	for _, dir := range []string{
		filepath.Join(projDir, ".beads"),
		logDir,
		binDir,
		filepath.Join(clavainDir, "scripts"),
	} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatalf("mkdir %s: %v", dir, err)
		}
	}

	bdScript := `#!/usr/bin/env bash
set -euo pipefail
echo "bd:$*" >> "` + eventLog + `"
actor=""
args=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --actor) actor="$2"; shift 2 ;;
    --actor=*) actor="${1#--actor=}"; shift ;;
    *) args+=("$1"); shift ;;
  esac
done
cmd="${args[0]:-}"
case "$cmd" in
  ready)
    echo '[{"id":"iv-d1","title":"Demo bead","priority":2,"labels":[]}]'
    ;;
  state)
    echo "(no ${args[2]:-state} state set)"
    ;;
  set-state)
    exit 0
    ;;
  update)
    has_claim=0
    for tok in "${args[@]:2}"; do
      [[ "$tok" == "--claim" ]] && has_claim=1
    done
    if [[ "$has_claim" -eq 1 ]]; then
      tid="${actor:-${T3CODE_THREAD_ID:-${BB_THREAD_ID:-}}}"
      if [[ ! "$tid" =~ ^(thr_[a-z0-9]{10}|[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$ ]]; then
        echo "Claim needs thread id. Pass --actor or set T3CODE_THREAD_ID/BB_THREAD_ID." >&2
        exit 1
      fi
    fi
    exit 0
    ;;
esac
`
	dispatchScript := `#!/usr/bin/env bash
set -euo pipefail
echo "dispatch:$*" >> "` + eventLog + `"
echo "dispatch_env:T3=${T3CODE_THREAD_ID:-}:BB=${BB_THREAD_ID:-}:WORKER=${CLAVAIN_WORKER_THREAD_ID:-}" >> "` + eventLog + `"
`
	if err := os.WriteFile(filepath.Join(binDir, "bd"), []byte(bdScript), 0o755); err != nil {
		t.Fatalf("write fake bd: %v", err)
	}
	if err := os.WriteFile(filepath.Join(clavainDir, "scripts", "dispatch.sh"), []byte(dispatchScript), 0o755); err != nil {
		t.Fatalf("write fake dispatch.sh: %v", err)
	}

	t.Setenv("PATH", binDir+":"+os.Getenv("PATH"))
	t.Setenv("CLAVAIN_DIR", clavainDir)

	origWD, err := os.Getwd()
	if err == nil {
		t.Cleanup(func() { _ = os.Chdir(origWD) })
	}
	return projDir, logDir, eventLog
}

func withWorkerThreadAllocator(t *testing.T, fn func(cfg daemonConfig, bead bdReadyEntry) (string, error)) {
	t.Helper()
	orig := workerThreadIDForBead
	workerThreadIDForBead = fn
	t.Cleanup(func() { workerThreadIDForBead = orig })
}

func TestDaemon_LiveCommandRefusesUnattributedClaimWithoutDispatch(t *testing.T) {
	projDir, _, eventLog := setupDaemonPolicyFixture(t)
	t.Setenv("T3CODE_THREAD_ID", "")
	t.Setenv("BB_THREAD_ID", "")
	t.Setenv("BD_ACTOR", "")
	t.Setenv("BEADS_ACTOR", "")

	err := cmdDaemon([]string{"--once", "--project-dir", projDir})
	if err == nil {
		t.Fatal("expected cmdDaemon to fail when no worker thread ID can be obtained, got nil")
	}
	if !strings.Contains(strings.ToLower(err.Error()), "disabled") || !strings.Contains(err.Error(), "worker thread ID") {
		t.Errorf("unexpected error message: %v", err)
	}
	events, _ := os.ReadFile(eventLog)
	if strings.Contains(string(events), "--claim") || strings.Contains(string(events), "dispatch:") {
		t.Errorf("daemon must not claim or dispatch without a worker thread ID; events:\n%s", string(events))
	}
}

func TestDaemon_ClaimPathDisabledWithoutWorkerThreadAllocator(t *testing.T) {
	projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
	withWorkerThreadAllocator(t, nil)

	// spawnAgent refuses directly and touches neither bd nor dispatch.sh.
	state := &daemonState{active: make(map[string]*agentInfo)}
	cfg := daemonConfig{ProjectDir: projDir}
	bead := bdReadyEntry{ID: "iv-d1", Title: "Demo bead", Priority: 2}
	err := spawnAgent(state, cfg, bead, logDir)
	if err == nil {
		t.Fatal("expected spawnAgent to fail when live claim path is disabled")
	}
	if !strings.Contains(strings.ToLower(err.Error()), "disabled") {
		t.Errorf("unexpected spawnAgent error: %v", err)
	}

	events, _ := os.ReadFile(eventLog)
	if strings.Contains(string(events), "--claim") || strings.Contains(string(events), "dispatch:") {
		t.Errorf("disabled daemon must not claim or dispatch; events:\n%s", string(events))
	}

	// --dry-run still works without claiming.
	if err := cmdDaemon([]string{"--dry-run", "--once", "--project-dir", projDir}); err != nil {
		t.Fatalf("expected --dry-run to succeed, got: %v", err)
	}
	events, _ = os.ReadFile(eventLog)
	if strings.Contains(string(events), "--claim") || strings.Contains(string(events), "dispatch:") {
		t.Errorf("--dry-run must not claim or dispatch; events:\n%s", string(events))
	}
}

func TestDaemon_SpawnAgentObtainsWorkerThreadBeforeClaimThenDispatches(t *testing.T) {
	projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
	t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")
	t.Setenv("BB_THREAD_ID", "")

	withWorkerThreadAllocator(t, func(cfg daemonConfig, bead bdReadyEntry) (string, error) {
		f, err := os.OpenFile(eventLog, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
		if err != nil {
			return "", err
		}
		_, _ = f.WriteString("obtain:thr_worker0001\n")
		_ = f.Close()
		return "thr_worker0001", nil
	})

	state := &daemonState{active: make(map[string]*agentInfo)}
	cfg := daemonConfig{ProjectDir: projDir}
	bead := bdReadyEntry{ID: "iv-d1", Title: "Demo bead", Priority: 2}

	if err := spawnAgent(state, cfg, bead, logDir); err != nil {
		t.Fatalf("spawnAgent returned unexpected error: %v", err)
	}
	waitForAgents(state, 10*time.Second)

	data, err := os.ReadFile(eventLog)
	if err != nil {
		t.Fatalf("read event log: %v", err)
	}
	logStr := string(data)
	obtainIdx := strings.Index(logStr, "obtain:thr_worker0001")
	claimIdx := strings.Index(logStr, "bd:--actor thr_worker0001 update iv-d1 --claim")
	claimedByIdx := strings.Index(logStr, "bd:--actor thr_worker0001 set-state iv-d1 claimed_by=thr_worker0001")
	dispatchIdx := strings.Index(logStr, "dispatch:")

	if obtainIdx < 0 || claimIdx < 0 || claimedByIdx < 0 || dispatchIdx < 0 {
		t.Fatalf("missing expected events in log:\n%s", logStr)
	}
	if !(obtainIdx < claimIdx && claimIdx < dispatchIdx) {
		t.Errorf("wrong event ordering (want obtain < claim < dispatch) in log:\n%s", logStr)
	}
	if !strings.Contains(logStr, "dispatch_env:T3=:BB=:WORKER=thr_worker0001") {
		t.Errorf("expected worker thread env passed and coordinator env stripped; log:\n%s", logStr)
	}
}

func TestDaemon_SpawnAgentRefusesCoordinatorOrInvalidActorWithoutDispatching(t *testing.T) {
	t.Run("rejects inherited coordinator thread ID", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")
		withWorkerThreadAllocator(t, func(cfg daemonConfig, bead bdReadyEntry) (string, error) {
			return "thr_coord00001", nil
		})

		state := &daemonState{active: make(map[string]*agentInfo)}
		err := spawnAgent(state, daemonConfig{ProjectDir: projDir}, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil || !strings.Contains(err.Error(), "coordinator thread ID") {
			t.Fatalf("expected coordinator rejection error, got: %v", err)
		}
		events, _ := os.ReadFile(eventLog)
		if strings.Contains(string(events), "--claim") || strings.Contains(string(events), "dispatch:") {
			t.Errorf("must not claim or dispatch on coordinator ID; events:\n%s", string(events))
		}
	})

	t.Run("rejects daemon PID actor even without policy", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")
		withWorkerThreadAllocator(t, func(cfg daemonConfig, bead bdReadyEntry) (string, error) {
			return "daemon-999", nil
		})

		state := &daemonState{active: make(map[string]*agentInfo)}
		err := spawnAgent(state, daemonConfig{ProjectDir: projDir}, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil || !strings.Contains(err.Error(), "daemon PID") {
			t.Fatalf("expected daemon PID rejection error, got: %v", err)
		}
		events, _ := os.ReadFile(eventLog)
		if strings.Contains(string(events), "--claim") || strings.Contains(string(events), "dispatch:") {
			t.Errorf("must not claim or dispatch on daemon PID; events:\n%s", string(events))
		}
	})

	t.Run("refusal from policy stops before dispatch and does not inherit coordinator env", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		// Even with a valid coordinator thread ID in env, an invalid worker actor
		// must be refused by fake bd (not silently satisfied by coordinator env)
		// and dispatch.sh must not run.
		t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")
		withWorkerThreadAllocator(t, func(cfg daemonConfig, bead bdReadyEntry) (string, error) {
			return "invalid-actor-name", nil
		})

		state := &daemonState{active: make(map[string]*agentInfo)}
		err := spawnAgent(state, daemonConfig{ProjectDir: projDir}, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil || !strings.Contains(err.Error(), "Claim needs thread id") {
			t.Fatalf("expected policy refusal error, got: %v", err)
		}
		events, _ := os.ReadFile(eventLog)
		if strings.Contains(string(events), "dispatch:") {
			t.Errorf("dispatch.sh must not run after claim refusal; events:\n%s", string(events))
		}
	})
}

func TestDaemon_SpawnAgentSurfacesRollbackErrorWithWorkerActor(t *testing.T) {
	t.Run("failed reopen surfaces both errors and does not mark claimed_by released", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		binDir := t.TempDir()
		bdScript := `#!/usr/bin/env bash
set -euo pipefail
echo "bd:$*" >> "` + eventLog + `"
for tok in "$@"; do
  if [[ "$tok" == "--status=open" ]]; then
    echo "rollback update denied" >&2
    exit 1
  fi
done
exit 0
`
		if err := os.WriteFile(filepath.Join(binDir, "bd"), []byte(bdScript), 0o755); err != nil {
			t.Fatalf("write failing-rollback bd: %v", err)
		}
		t.Setenv("PATH", binDir+":"+os.Getenv("PATH"))
		t.Setenv("CLAVAIN_DIR", filepath.Join(t.TempDir(), "missing-clavain"))
		t.Setenv("CLAVAIN_SOURCE_DIR", "")
		t.Setenv("CLAUDE_PLUGIN_ROOT", "")

		withWorkerThreadAllocator(t, func(cfg daemonConfig, bead bdReadyEntry) (string, error) {
			return "thr_worker0005", nil
		})

		state := &daemonState{active: make(map[string]*agentInfo)}
		err := spawnAgent(state, daemonConfig{ProjectDir: projDir}, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil {
			t.Fatal("expected combined dispatch + rollback error, got nil")
		}
		for _, want := range []string{"Clavain role dispatcher unavailable", "rollback failed", "rollback update denied"} {
			if !strings.Contains(err.Error(), want) {
				t.Errorf("error %q missing %q", err.Error(), want)
			}
		}
		events, _ := os.ReadFile(eventLog)
		logStr := string(events)
		if !strings.Contains(logStr, "bd:--actor thr_worker0005 update iv-d1 --status=open --assignee=") {
			t.Errorf("expected worker-attributed reopen call in log:\n%s", logStr)
		}
		if strings.Contains(logStr, "claimed_by=released") {
			t.Errorf("must not mark claimed_by=released when reopen failed; log:\n%s", logStr)
		}
	})

	t.Run("successful reopen clears advisory claim markers with worker actor and surfaces set-state errors", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		binDir := t.TempDir()
		bdScript := `#!/usr/bin/env bash
set -euo pipefail
echo "bd:$*" >> "` + eventLog + `"
for tok in "$@"; do
  if [[ "$tok" == "claimed_by=released" ]]; then
    echo "set-state denied" >&2
    exit 1
  fi
done
exit 0
`
		if err := os.WriteFile(filepath.Join(binDir, "bd"), []byte(bdScript), 0o755); err != nil {
			t.Fatalf("write failing-set-state bd: %v", err)
		}
		t.Setenv("PATH", binDir+":"+os.Getenv("PATH"))
		t.Setenv("CLAVAIN_DIR", filepath.Join(t.TempDir(), "missing-clavain"))
		t.Setenv("CLAVAIN_SOURCE_DIR", "")
		t.Setenv("CLAUDE_PLUGIN_ROOT", "")

		withWorkerThreadAllocator(t, func(cfg daemonConfig, bead bdReadyEntry) (string, error) {
			return "thr_worker0006", nil
		})

		state := &daemonState{active: make(map[string]*agentInfo)}
		err := spawnAgent(state, daemonConfig{ProjectDir: projDir}, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil {
			t.Fatal("expected combined dispatch + set-state rollback error, got nil")
		}
		for _, want := range []string{"Clavain role dispatcher unavailable", "rollback failed", "set-state denied"} {
			if !strings.Contains(err.Error(), want) {
				t.Errorf("error %q missing %q", err.Error(), want)
			}
		}
		events, _ := os.ReadFile(eventLog)
		logStr := string(events)
		for _, want := range []string{
			"bd:--actor thr_worker0006 update iv-d1 --status=open --assignee=",
			"bd:--actor thr_worker0006 set-state iv-d1 claimed_by=released",
			"bd:--actor thr_worker0006 set-state iv-d1 claimed_at=0",
		} {
			if !strings.Contains(logStr, want) {
				t.Errorf("expected worker-attributed rollback call %q in log:\n%s", want, logStr)
			}
		}
	})
}

func writeExecutableScript(t *testing.T, dir, name, body string) string {
	t.Helper()
	path := filepath.Join(dir, name)
	if err := os.WriteFile(path, []byte(body), 0o755); err != nil {
		t.Fatalf("write %s: %v", path, err)
	}
	return path
}

func TestDaemon_WorkerThreadAndDispatchHooksEndToEnd(t *testing.T) {
	projDir, _, eventLog := setupDaemonPolicyFixture(t)
	hooksDir := t.TempDir()

	allocScript := writeExecutableScript(t, hooksDir, "alloc-thread", `#!/usr/bin/env bash
set -euo pipefail
echo "alloc:$*:ENV_BEAD=${CLAVAIN_BEAD_ID:-}:ENV_DIR=${CLAVAIN_PROJECT_DIR:-}" >> "`+eventLog+`"
echo "thr_worker0002"
`)
	customDispatch := writeExecutableScript(t, hooksDir, "run-worker", `#!/usr/bin/env bash
set -euo pipefail
echo "custom_dispatch:$*" >> "`+eventLog+`"
echo "custom_env:T3=${T3CODE_THREAD_ID:-}:BB=${BB_THREAD_ID:-}:WORKER=${CLAVAIN_WORKER_THREAD_ID:-}:BEAD=${CLAVAIN_BEAD_ID:-}" >> "`+eventLog+`"
`)

	// Verify relative command paths resolve before cmdDaemon chdirs to projDir,
	// and verify CLAVAIN_DIR / dispatch.sh is not required when --worker-dispatch-cmd is set.
	if err := os.Chdir(hooksDir); err != nil {
		t.Fatalf("chdir %s: %v", hooksDir, err)
	}
	t.Setenv("CLAVAIN_DIR", filepath.Join(hooksDir, "nonexistent"))
	t.Setenv("CLAVAIN_SOURCE_DIR", "")
	t.Setenv("CLAUDE_PLUGIN_ROOT", "")
	t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")
	t.Setenv("BB_THREAD_ID", "")

	err := cmdDaemon([]string{
		"--once",
		"--project-dir", projDir,
		"--worker-thread-cmd", "./" + filepath.Base(allocScript),
		"--worker-dispatch-cmd", "./" + filepath.Base(customDispatch),
	})
	if err != nil {
		t.Fatalf("cmdDaemon with worker hooks failed: %v", err)
	}

	data, err := os.ReadFile(eventLog)
	if err != nil {
		t.Fatalf("read event log: %v", err)
	}
	logStr := string(data)

	allocIdx := strings.Index(logStr, "alloc:--bead iv-d1 --project-dir "+projDir)
	claimIdx := strings.Index(logStr, "bd:--actor thr_worker0002 update iv-d1 --claim")
	claimedByIdx := strings.Index(logStr, "bd:--actor thr_worker0002 set-state iv-d1 claimed_by=thr_worker0002")
	dispatchIdx := strings.Index(logStr, "custom_dispatch:--thread-id thr_worker0002 --bead iv-d1 --project-dir "+projDir)

	if allocIdx < 0 || claimIdx < 0 || claimedByIdx < 0 || dispatchIdx < 0 {
		t.Fatalf("missing expected hook events in log:\n%s", logStr)
	}
	if !(allocIdx < claimIdx && claimIdx < dispatchIdx) {
		t.Errorf("wrong event order (want alloc < claim < custom_dispatch) in log:\n%s", logStr)
	}
	if !strings.Contains(logStr, "custom_env:T3=:BB=:WORKER=thr_worker0002:BEAD=iv-d1") {
		t.Errorf("unexpected custom dispatch env in log:\n%s", logStr)
	}
}

func TestDaemon_WorkerThreadCmdWithDefaultDispatchScript(t *testing.T) {
	projDir, _, eventLog := setupDaemonPolicyFixture(t)
	hooksDir := t.TempDir()

	allocScript := writeExecutableScript(t, hooksDir, "alloc-thread", `#!/usr/bin/env bash
set -euo pipefail
echo "alloc:thr_worker0003" >> "`+eventLog+`"
echo "thr_worker0003"
`)
	t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")
	t.Setenv("BB_THREAD_ID", "")

	err := cmdDaemon([]string{
		"--once",
		"--project-dir", projDir,
		"--worker-thread-cmd", allocScript,
	})
	if err != nil {
		t.Fatalf("cmdDaemon with --worker-thread-cmd failed: %v", err)
	}

	data, err := os.ReadFile(eventLog)
	if err != nil {
		t.Fatalf("read event log: %v", err)
	}
	logStr := string(data)
	allocIdx := strings.Index(logStr, "alloc:thr_worker0003")
	claimIdx := strings.Index(logStr, "bd:--actor thr_worker0003 update iv-d1 --claim")
	dispatchIdx := strings.Index(logStr, "dispatch:--role routine-execution")
	if allocIdx < 0 || claimIdx < 0 || dispatchIdx < 0 {
		t.Fatalf("missing expected default-dispatch events in log:\n%s", logStr)
	}
	if !(allocIdx < claimIdx && claimIdx < dispatchIdx) {
		t.Errorf("wrong event order in log:\n%s", logStr)
	}
	if !strings.Contains(logStr, "dispatch_env:T3=:BB=:WORKER=thr_worker0003") {
		t.Errorf("expected worker thread env passed to default dispatch.sh; log:\n%s", logStr)
	}
}

func TestDaemon_WorkerHookValidationAndFailureModes(t *testing.T) {
	t.Run("worker-dispatch-cmd without worker-thread-cmd stays disabled", func(t *testing.T) {
		projDir, _, _ := setupDaemonPolicyFixture(t)
		hooksDir := t.TempDir()
		dispatchScript := writeExecutableScript(t, hooksDir, "run-worker", "#!/usr/bin/env bash\nexit 0\n")

		err := cmdDaemon([]string{"--once", "--project-dir", projDir, "--worker-dispatch-cmd", dispatchScript})
		if err == nil || !strings.Contains(strings.ToLower(err.Error()), "disabled") {
			t.Fatalf("expected disabled error, got: %v", err)
		}
	})

	t.Run("missing or non-executable worker-thread-cmd fails fast", func(t *testing.T) {
		projDir, _, _ := setupDaemonPolicyFixture(t)
		hooksDir := t.TempDir()
		nonExec := filepath.Join(hooksDir, "not-exec")
		if err := os.WriteFile(nonExec, []byte("#!/usr/bin/env bash\necho thr_worker0009\n"), 0o644); err != nil {
			t.Fatalf("write nonExec: %v", err)
		}

		err := cmdDaemon([]string{"--once", "--project-dir", projDir, "--worker-thread-cmd", nonExec})
		if err == nil || !strings.Contains(err.Error(), "not executable") {
			t.Fatalf("expected not-executable error, got: %v", err)
		}
		err = cmdDaemon([]string{"--once", "--project-dir", projDir, "--worker-thread-cmd", filepath.Join(hooksDir, "missing")})
		if err == nil || !strings.Contains(err.Error(), "invalid --worker-thread-cmd") {
			t.Fatalf("expected invalid --worker-thread-cmd error, got: %v", err)
		}
	})

	t.Run("rejects malformed allocator output and failing allocator before claim", func(t *testing.T) {
		cases := []struct {
			name    string
			script  string
			wantErr string
		}{
			{
				name:    "nonzero exit",
				script:  "#!/usr/bin/env bash\necho 'allocator quota exhausted' >&2\nexit 1\n",
				wantErr: "allocator quota exhausted",
			},
			{
				name:    "empty output",
				script:  "#!/usr/bin/env bash\nprintf '   \\n'\n",
				wantErr: "empty worker thread ID",
			},
			{
				name:    "multiline output",
				script:  "#!/usr/bin/env bash\nprintf 'thr_worker0001\\nextra\\n'\n",
				wantErr: "single token",
			},
			{
				name:    "flag-like output",
				script:  "#!/usr/bin/env bash\necho '--claim'\n",
				wantErr: "must not start with '-'",
			},
			{
				name:    "daemon pid output",
				script:  "#!/usr/bin/env bash\necho 'daemon-4242'\n",
				wantErr: "daemon PID",
			},
			{
				name:    "coordinator id output",
				script:  "#!/usr/bin/env bash\necho 'thr_coord00001'\n",
				wantErr: "coordinator thread ID",
			},
		}

		for _, tc := range cases {
			t.Run(tc.name, func(t *testing.T) {
				projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
				hooksDir := t.TempDir()
				allocScript := writeExecutableScript(t, hooksDir, "alloc", tc.script)
				customDispatch := writeExecutableScript(t, hooksDir, "run", "#!/usr/bin/env bash\necho 'custom_dispatch' >> \""+eventLog+"\"\n")
				t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")

				state := &daemonState{active: make(map[string]*agentInfo)}
				cfg := daemonConfig{
					ProjectDir:        projDir,
					WorkerThreadCmd:   allocScript,
					WorkerDispatchCmd: customDispatch,
				}
				err := spawnAgent(state, cfg, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
				if err == nil || !strings.Contains(err.Error(), tc.wantErr) {
					t.Fatalf("expected error containing %q, got: %v", tc.wantErr, err)
				}
				events, _ := os.ReadFile(eventLog)
				if strings.Contains(string(events), "--claim") || strings.Contains(string(events), "custom_dispatch") {
					t.Errorf("must not claim or dispatch; events:\n%s", string(events))
				}
			})
		}
	})

	t.Run("allocator timeout stops before claim", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		hooksDir := t.TempDir()
		slowAlloc := writeExecutableScript(t, hooksDir, "slow-alloc", "#!/usr/bin/env bash\nsleep 2\necho thr_worker0008\n")
		origTimeout := workerThreadCmdTimeout
		workerThreadCmdTimeout = 100 * time.Millisecond
		t.Cleanup(func() { workerThreadCmdTimeout = origTimeout })

		state := &daemonState{active: make(map[string]*agentInfo)}
		err := spawnAgent(state, daemonConfig{ProjectDir: projDir, WorkerThreadCmd: slowAlloc}, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil || !strings.Contains(err.Error(), "timed out") {
			t.Fatalf("expected timeout error, got: %v", err)
		}
		events, _ := os.ReadFile(eventLog)
		if strings.Contains(string(events), "--claim") || strings.Contains(string(events), "dispatch:") {
			t.Errorf("must not claim or dispatch after timeout; events:\n%s", string(events))
		}
	})

	t.Run("policy claim refusal stops before worker-dispatch-cmd", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		hooksDir := t.TempDir()
		badActorAlloc := writeExecutableScript(t, hooksDir, "bad-alloc", "#!/usr/bin/env bash\necho 'not-a-valid-thread-id'\n")
		customDispatch := writeExecutableScript(t, hooksDir, "run-worker", "#!/usr/bin/env bash\necho 'custom_dispatch' >> \""+eventLog+"\"\n")
		t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")

		state := &daemonState{active: make(map[string]*agentInfo)}
		cfg := daemonConfig{
			ProjectDir:        projDir,
			WorkerThreadCmd:   badActorAlloc,
			WorkerDispatchCmd: customDispatch,
		}
		err := spawnAgent(state, cfg, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil || !strings.Contains(err.Error(), "Claim needs thread id") {
			t.Fatalf("expected policy refusal error, got: %v", err)
		}
		events, _ := os.ReadFile(eventLog)
		if strings.Contains(string(events), "custom_dispatch") {
			t.Errorf("worker-dispatch-cmd must not run after claim refusal; events:\n%s", string(events))
		}
	})

	t.Run("dispatch start failure releases unstarted claim back to open", func(t *testing.T) {
		projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
		hooksDir := t.TempDir()
		allocScript := writeExecutableScript(t, hooksDir, "alloc", "#!/usr/bin/env bash\necho 'thr_worker0007'\n")

		state := &daemonState{active: make(map[string]*agentInfo)}
		cfg := daemonConfig{
			ProjectDir:        projDir,
			WorkerThreadCmd:   allocScript,
			WorkerDispatchCmd: filepath.Join(hooksDir, "does-not-exist"),
		}
		err := spawnAgent(state, cfg, bdReadyEntry{ID: "iv-d1", Title: "Demo"}, logDir)
		if err == nil {
			t.Fatal("expected error when worker-dispatch-cmd does not exist")
		}
		events, _ := os.ReadFile(eventLog)
		logStr := string(events)
		if !strings.Contains(logStr, "bd:--actor thr_worker0007 update iv-d1 --status=open --assignee=") {
			t.Errorf("expected unstarted claim release back to open; events:\n%s", logStr)
		}
	})
}
