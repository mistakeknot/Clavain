package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// strictGateFixture builds a hermetic temporary environment with valid agency-spec.yaml,
// handoff-contracts.yaml, fake bd, and fake ic scripts on PATH so every strict-gate
// failure site can be isolated one dependency at a time without touching host state.
type strictGateFixture struct {
	root       string
	binDir     string
	configDir  string
	callLog    string
	artifactOK string
}

func newStrictGateFixture(t *testing.T) *strictGateFixture {
	t.Helper()
	root := t.TempDir()
	binDir := filepath.Join(root, "bin")
	configDir := filepath.Join(root, "config")
	if err := os.MkdirAll(binDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(configDir, 0o755); err != nil {
		t.Fatal(err)
	}
	callLog := filepath.Join(root, "calls.log")

	agencySpec := `version: "1.0"
stages:
  ship:
    phases: ["shipping"]
    gates:
      mode: "enforce"
`
	if err := os.WriteFile(filepath.Join(configDir, "agency-spec.yaml"), []byte(agencySpec), 0o644); err != nil {
		t.Fatal(err)
	}

	handoffContracts := `version: "1.0"
contracts:
  plan:
    content:
      min_total_words: 5
      required_sections:
        - id: summary
          heading_pattern: "(?i)summary"
`
	if err := os.WriteFile(filepath.Join(configDir, "handoff-contracts.yaml"), []byte(handoffContracts), 0o644); err != nil {
		t.Fatal(err)
	}

	artifactOK := filepath.Join(root, "plan.md")
	if err := os.WriteFile(artifactOK, []byte("# Summary\nValid plan content here.\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	bdScript := `#!/usr/bin/env bash
printf 'bd %s\n' "$*" >> "${TEST_CALL_LOG}"
if [[ "${1:-}" == "state" && "${3:-}" == "ic_run_id" ]]; then
  if [[ -n "${FAKE_BD_RUN_ID_RC:-}" && "${FAKE_BD_RUN_ID_RC}" != "0" ]]; then
    exit "${FAKE_BD_RUN_ID_RC}"
  fi
  printf '%s\n' "${FAKE_RUN_ID-run-test-1}"
  exit 0
fi
exit 0
`
	if err := os.WriteFile(filepath.Join(binDir, "bd"), []byte(bdScript), 0o755); err != nil {
		t.Fatal(err)
	}

	icScript := `#!/usr/bin/env bash
printf 'ic %s\n' "$*" >> "${TEST_CALL_LOG}"
if [[ "${1:-}" == "health" ]]; then
  exit "${FAKE_IC_HEALTH_RC:-0}"
fi
if [[ "${1:-}" == "--json" && "${2:-}" == "run" && "${3:-}" == "artifact" && "${4:-}" == "list" ]]; then
  if [[ -n "${FAKE_IC_ARTIFACT_RC:-}" && "${FAKE_IC_ARTIFACT_RC}" != "0" ]]; then
    exit "${FAKE_IC_ARTIFACT_RC}"
  fi
  printf '%s\n' "${FAKE_IC_ARTIFACTS:-[]}"
  exit 0
fi
if [[ "${1:-}" == "gate" && "${2:-}" == "check" ]]; then
  exit "${FAKE_IC_GATE_RC:-0}"
fi
exit 0
`
	if err := os.WriteFile(filepath.Join(binDir, "ic"), []byte(icScript), 0o755); err != nil {
		t.Fatal(err)
	}

	t.Setenv("PATH", binDir+":/usr/bin:/bin")
	t.Setenv("CLAVAIN_CONFIG_DIR", configDir)
	t.Setenv("CLAVAIN_DIR", "")
	t.Setenv("CLAVAIN_SOURCE_DIR", "")
	t.Setenv("CLAUDE_PLUGIN_ROOT", "")
	t.Setenv("SPRINT_LIB_PROJECT_DIR", root)
	t.Setenv("CLAVAIN_SKIP_GATE", "")
	t.Setenv("CLAVAIN_SKIP_HANDOFF", "")
	t.Setenv("TEST_CALL_LOG", callLog)
	// Explicitly reset all fake-binary control vars so ambient env never leaks in.
	t.Setenv("FAKE_BD_RUN_ID_RC", "0")
	t.Setenv("FAKE_RUN_ID", "run-test-1")
	t.Setenv("FAKE_IC_HEALTH_RC", "0")
	t.Setenv("FAKE_IC_ARTIFACT_RC", "0")
	t.Setenv("FAKE_IC_ARTIFACTS", "[]")
	t.Setenv("FAKE_IC_GATE_RC", "0")
	t.Chdir(root)

	icBin = ""
	runIDCache = make(map[string]string)
	t.Cleanup(func() {
		icBin = ""
		runIDCache = make(map[string]string)
	})

	return &strictGateFixture{
		root:       root,
		binDir:     binDir,
		configDir:  configDir,
		callLog:    callLog,
		artifactOK: artifactOK,
	}
}

func assertGateExitCode(t *testing.T, err error, want int, wantSubstr string) {
	t.Helper()
	if err == nil {
		t.Fatalf("expected error with exit code %d, got nil", want)
	}
	var ec interface{ ExitCode() int }
	if !errors.As(err, &ec) {
		t.Fatalf("expected ExitCoder(%d), got plain error: %v", want, err)
	}
	if ec.ExitCode() != want {
		t.Fatalf("expected ExitCode %d, got %d (err=%v)", want, ec.ExitCode(), err)
	}
	if wantSubstr != "" && !strings.Contains(err.Error(), wantSubstr) {
		t.Fatalf("expected error %q to contain %q", err.Error(), wantSubstr)
	}
}

func TestEnforceGateStrictIsolatedFailureSites(t *testing.T) {
	t.Run("baseline_valid_strict_passes", func(t *testing.T) {
		fx := newStrictGateFixture(t)
		if err := cmdEnforceGate([]string{"--strict", "bead-ok", "shipping", ""}); err != nil {
			t.Fatalf("expected baseline strict enforce-gate to pass, got: %v", err)
		}
		calls, _ := os.ReadFile(fx.callLog)
		if !strings.Contains(string(calls), "ic gate check run-test-1") {
			t.Fatalf("expected ic gate check invocation, got calls:\n%s", string(calls))
		}
	})

	t.Run("skip_gate_env_refused_in_strict", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		t.Setenv("CLAVAIN_SKIP_GATE", "override")
		err := cmdEnforceGate([]string{"--strict", "bead-skip", "shipping", ""})
		assertGateExitCode(t, err, 3, "CLAVAIN_SKIP_GATE")
	})

	t.Run("skip_handoff_env_refused_in_strict", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		t.Setenv("CLAVAIN_SKIP_HANDOFF", "1")
		err := cmdEnforceGate([]string{"--strict", "bead-handoff-skip", "shipping", ""})
		assertGateExitCode(t, err, 3, "CLAVAIN_SKIP_HANDOFF")
	})

	t.Run("missing_agency_spec_refused_in_strict", func(t *testing.T) {
		fx := newStrictGateFixture(t)
		if err := os.Remove(filepath.Join(fx.configDir, "agency-spec.yaml")); err != nil {
			t.Fatal(err)
		}
		err := cmdEnforceGate([]string{"--strict", "bead-nospec", "shipping", ""})
		assertGateExitCode(t, err, 3, "agency spec unavailable")
	})

	t.Run("missing_handoff_contracts_refused_in_strict", func(t *testing.T) {
		fx := newStrictGateFixture(t)
		if err := os.Remove(filepath.Join(fx.configDir, "handoff-contracts.yaml")); err != nil {
			t.Fatal(err)
		}
		err := cmdEnforceGate([]string{"--strict", "bead-nocontract", "shipping", ""})
		assertGateExitCode(t, err, 3, "handoff evaluation failed")
	})

	t.Run("handoff_artifact_list_error_refused_in_strict", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		t.Setenv("FAKE_IC_ARTIFACT_RC", "2")
		err := cmdEnforceGate([]string{"--strict", "bead-art-err", "shipping", ""})
		assertGateExitCode(t, err, 3, "handoff evaluation failed")
	})

	t.Run("handoff_unreadable_artifact_file_returns_exit_3_unverifiable", func(t *testing.T) {
		fx := newStrictGateFixture(t)
		missingPlan := filepath.Join(fx.root, "does-not-exist-plan.md")
		t.Setenv("FAKE_IC_ARTIFACTS", `[{"type":"plan","path":"`+missingPlan+`"}]`)
		err := cmdEnforceGate([]string{"--strict", "bead-missing-art", "shipping", ""})
		assertGateExitCode(t, err, 3, "read artifact plan")
	})

	t.Run("handoff_contract_failure_blocks_with_exit_1", func(t *testing.T) {
		fx := newStrictGateFixture(t)
		badPlan := filepath.Join(fx.root, "bad-plan.md")
		if err := os.WriteFile(badPlan, []byte("tiny\n"), 0o644); err != nil {
			t.Fatal(err)
		}
		t.Setenv("FAKE_IC_ARTIFACTS", `[{"type":"plan","path":"`+badPlan+`"}]`)
		err := cmdEnforceGate([]string{"--strict", "bead-bad-art", "shipping", ""})
		assertGateExitCode(t, err, 1, "handoff contract failed")
	})

	t.Run("unresolved_run_id_refused_in_strict", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		t.Setenv("FAKE_RUN_ID", "")
		err := cmdEnforceGate([]string{"--strict", "bead-norun", "shipping", ""})
		assertGateExitCode(t, err, 3, "UNVERIFIABLE")
	})

	t.Run("ic_unhealthy_refused_in_strict", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		t.Setenv("FAKE_IC_HEALTH_RC", "1")
		err := cmdEnforceGate([]string{"--strict", "bead-noic", "shipping", ""})
		assertGateExitCode(t, err, 3, "ic binary unavailable")
	})

	t.Run("ic_gate_check_exit_1_blocks_with_exit_1", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		t.Setenv("FAKE_IC_GATE_RC", "1")
		err := cmdEnforceGate([]string{"--strict", "bead-gate-block", "shipping", ""})
		assertGateExitCode(t, err, 1, "BLOCKED")
	})

	t.Run("ic_gate_check_exit_2_maps_to_exit_3_unverifiable", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		t.Setenv("FAKE_IC_GATE_RC", "2")
		err := cmdEnforceGate([]string{"--strict", "bead-gate-operr", "shipping", ""})
		assertGateExitCode(t, err, 3, "operational error")
	})

	t.Run("corrupt_satisfaction_json_refused_in_strict", func(t *testing.T) {
		fx := newStrictGateFixture(t)
		satDir := filepath.Join(fx.root, ".clavain", "scenarios", "satisfaction")
		if err := os.MkdirAll(satDir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(satDir, "satisfaction-bad.json"), []byte("{corrupt"), 0o644); err != nil {
			t.Fatal(err)
		}
		err := cmdEnforceGate([]string{"--strict", "bead-sat-bad", "shipping", ""})
		assertGateExitCode(t, err, 3, "malformed satisfaction result")
	})

	t.Run("unknown_flag_and_extra_positional_refused_with_exit_3", func(t *testing.T) {
		_ = newStrictGateFixture(t)
		err := cmdEnforceGate([]string{"--strct", "bead-flag", "shipping", ""})
		assertGateExitCode(t, err, 3, "unknown flag")

		err = cmdEnforceGate([]string{"--strict", "bead-arity", "shipping", "art", "extra"})
		assertGateExitCode(t, err, 3, "invalid arguments")
	})

	t.Run("legacy_skip_gate_hermetic_without_strict", func(t *testing.T) {
		fx := newStrictGateFixture(t)
		t.Setenv("CLAVAIN_SKIP_GATE", "legacy-caller")
		if err := cmdEnforceGate([]string{"bead-legacy", "shipping", ""}); err != nil {
			t.Fatalf("unexpected error in legacy non-strict mode: %v", err)
		}
		calls, _ := os.ReadFile(fx.callLog)
		if strings.Contains(string(calls), "ic gate check") {
			t.Fatalf("legacy skip should not invoke ic gate check, got:\n%s", string(calls))
		}
	})
}
