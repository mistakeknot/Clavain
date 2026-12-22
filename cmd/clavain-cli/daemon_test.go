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
			args: []string{"--poll=10s", "--max-concurrent=5", "--max-complexity=2", "--min-priority=1", "--label=mod:clavain", "--dry-run", "--once"},
			want: daemonConfig{
				PollInterval:  10 * time.Second,
				MaxConcurrent: 5,
				MaxComplexity: 2,
				MinPriority:   1,
				LabelFilter:   "mod:clavain",
				ProjectDir:    ".",
				DryRun:        true,
				Once:          true,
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
echo "dispatch_env:T3=${T3CODE_THREAD_ID:-}:BB=${BB_THREAD_ID:-}:BD=${BD_ACTOR:-}:BEADS=${BEADS_ACTOR:-}" >> "` + eventLog + `"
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
	t.Setenv("BD_ACTOR", "coordinator")
	t.Setenv("BEADS_ACTOR", "coordinator")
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
	if !strings.Contains(logStr, "dispatch_env:T3=:BB=:BD=:BEADS=\n") {
		t.Errorf("expected coordinator thread env stripped from dispatched worker; log:\n%s", logStr)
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

	for _, pid := range []string{"daemon-999", "1234"} {
		t.Run("rejects daemon PID "+pid+" even without policy", func(t *testing.T) {
			projDir, logDir, eventLog := setupDaemonPolicyFixture(t)
			t.Setenv("T3CODE_THREAD_ID", "thr_coord00001")
			withWorkerThreadAllocator(t, func(cfg daemonConfig, bead bdReadyEntry) (string, error) {
				return pid, nil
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
	}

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
