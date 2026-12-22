package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestResolveRunID_Empty(t *testing.T) {
	_, err := resolveRunID("")
	if err == nil {
		t.Error("expected error for empty bead ID")
	}
}

func TestDefaultBudget(t *testing.T) {
	tests := []struct {
		complexity int
		want       int64
	}{
		{1, 50000},
		{2, 100000},
		{3, 250000},
		{4, 500000},
		{5, 1000000},
		{0, 1000000},  // default (out of range)
		{99, 1000000}, // default (out of range)
		{-1, 1000000}, // default (negative)
	}
	for _, tt := range tests {
		got := defaultBudget(tt.complexity)
		if got != tt.want {
			t.Errorf("defaultBudget(%d) = %d, want %d", tt.complexity, got, tt.want)
		}
	}
}

func TestRunIDCache(t *testing.T) {
	// Verify cache returns stored values
	runIDCache["test-bead"] = "test-run-123"
	defer delete(runIDCache, "test-bead")

	// resolveRunID should hit cache and not call bd
	got, err := resolveRunID("test-bead")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if got != "test-run-123" {
		t.Errorf("resolveRunID(cached) = %q, want %q", got, "test-run-123")
	}
}

func TestBeadIDPattern(t *testing.T) {
	tests := []struct {
		input string
		want  string
	}{
		{"Created iv-abc123", "iv-abc123"},
		{"Bead Epic-xyz99 created", "Epic-xyz99"},
		{"no match here 123", ""},
		{"iv-sevis (F1)", "iv-sevis"},
	}
	for _, tt := range tests {
		got := beadIDPattern.FindString(tt.input)
		if got != tt.want {
			t.Errorf("beadIDPattern.FindString(%q) = %q, want %q", tt.input, got, tt.want)
		}
	}
}

func TestMustGetwd(t *testing.T) {
	wd := mustGetwd()
	if wd == "" {
		t.Error("mustGetwd returned empty string")
	}
}

func setupSprintPolicyFakes(t *testing.T, enforcePolicy bool) (bdLog, icLog string) {
	t.Helper()
	binDir := t.TempDir()
	bdLog = filepath.Join(binDir, "bd.log")
	icLog = filepath.Join(binDir, "ic.log")

	enforceStr := "0"
	if enforcePolicy {
		enforceStr = "1"
	}

	bdScript := `#!/usr/bin/env bash
set -euo pipefail
echo "bd $*" >> "` + bdLog + `"
case "${1:-}" in
  create)
    echo "Created iv-go42"
    ;;
  set-state|label)
    exit 0
    ;;
  update)
    if [[ "` + enforceStr + `" == "1" ]]; then
      for tok in "$@"; do
        if [[ "$tok" == "--status=in_progress" ]]; then
          tid="${T3CODE_THREAD_ID:-${BB_THREAD_ID:-}}"
          if [[ ! "$tid" =~ ^(thr_[a-z0-9]{10}|[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$ ]]; then
            echo "Claim needs thread id. Set T3CODE_THREAD_ID or BB_THREAD_ID." >&2
            exit 1
          fi
        fi
      done
    fi
    exit 0
    ;;
esac
`
	icScript := `#!/usr/bin/env bash
set -euo pipefail
echo "ic $*" >> "` + icLog + `"
case "${1:-}" in
  health)
    exit 0
    ;;
  run)
    case "${2:-}" in
      create) echo "run-go-42" ;;
      phase) echo "brainstorm" ;;
      *) exit 0 ;;
    esac
    ;;
  situation)
    exit 0
    ;;
esac
`
	if err := os.WriteFile(filepath.Join(binDir, "bd"), []byte(bdScript), 0o755); err != nil {
		t.Fatalf("write fake bd: %v", err)
	}
	if err := os.WriteFile(filepath.Join(binDir, "ic"), []byte(icScript), 0o755); err != nil {
		t.Fatalf("write fake ic: %v", err)
	}

	origICBin := icBin
	icBin = ""
	t.Cleanup(func() {
		icBin = origICBin
		delete(runIDCache, "iv-go42")
	})
	t.Setenv("PATH", binDir+":"+os.Getenv("PATH"))
	t.Setenv("CLAVAIN_CONFIG_DIR", "")
	return bdLog, icLog
}

func TestCmdSprintCreate_AttributedStatusUpdateSucceeds(t *testing.T) {
	bdLog, icLog := setupSprintPolicyFakes(t, true)
	t.Setenv("T3CODE_THREAD_ID", "11111111-1111-4111-8111-111111111111")
	t.Setenv("BB_THREAD_ID", "")

	if err := cmdSprintCreate([]string{"Attributed Sprint"}); err != nil {
		t.Fatalf("cmdSprintCreate returned unexpected error: %v", err)
	}

	bdCalls, _ := os.ReadFile(bdLog)
	if !strings.Contains(string(bdCalls), "bd update iv-go42 --status=in_progress") {
		t.Fatalf("expected bd status update in log, got:\n%s", string(bdCalls))
	}
	icCalls, _ := os.ReadFile(icLog)
	if !strings.Contains(string(icCalls), "ic run create ") {
		t.Fatalf("expected ic run create in log, got:\n%s", string(icCalls))
	}
}

func TestCmdSprintCreate_UnattributedStatusRefusalStopsBeforeRun(t *testing.T) {
	bdLog, icLog := setupSprintPolicyFakes(t, true)
	t.Setenv("T3CODE_THREAD_ID", "")
	t.Setenv("BB_THREAD_ID", "")
	t.Setenv("BD_ACTOR", "")
	t.Setenv("BEADS_ACTOR", "")

	err := cmdSprintCreate([]string{"Unattributed Sprint"})
	if err == nil {
		t.Fatal("expected error when bd refuses --status=in_progress, got nil")
	}
	for _, want := range []string{"iv-go42", "remains open", "Claim needs thread id"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error %q missing %q", err.Error(), want)
		}
	}

	icCalls, _ := os.ReadFile(icLog)
	if strings.Contains(string(icCalls), "ic run create") {
		t.Errorf("ic run create must not run after status refusal; ic log:\n%s", string(icCalls))
	}
	bdCalls, _ := os.ReadFile(bdLog)
	if strings.Contains(string(bdCalls), "--status=cancelled") {
		t.Errorf("open epic must not be cancelled on status refusal; bd log:\n%s", string(bdCalls))
	}
}

func TestCmdSprintCreate_NoPolicyUnchanged(t *testing.T) {
	_, icLog := setupSprintPolicyFakes(t, false)
	t.Setenv("T3CODE_THREAD_ID", "")
	t.Setenv("BB_THREAD_ID", "")

	if err := cmdSprintCreate([]string{"Plain Sprint"}); err != nil {
		t.Fatalf("cmdSprintCreate without policy failed: %v", err)
	}
	icCalls, _ := os.ReadFile(icLog)
	if !strings.Contains(string(icCalls), "ic run create ") {
		t.Fatalf("expected ic run create in log, got:\n%s", string(icCalls))
	}
}
