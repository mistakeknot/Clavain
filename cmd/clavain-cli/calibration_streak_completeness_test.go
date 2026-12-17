package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func seedCleanReceiptsAtTimes(t *testing.T, root string, sprintIDs []string, times []time.Time, allNoopRouting bool) {
	t.Helper()
	hashes := map[string]string{
		"routing":        "h-routing-0",
		"gate_threshold": "h-gate-0",
		"phase_cost":     "h-phase-0",
	}
	for i, sid := range sprintIDs {
		ts := times[i].UTC().Format(time.RFC3339Nano)
		routingOutcome := CalibrationOutcomeUpdated
		nextRoutingHash := fmt.Sprintf("h-routing-%d", i+1)
		if allNoopRouting {
			routingOutcome = CalibrationOutcomeValidNoop
			nextRoutingHash = hashes["routing"]
		}
		rec := CalibrationReceipt{
			SessionID: fmt.Sprintf("sess-%s", sid),
			SprintID:  sid,
			Host:      "test-host",
			Timestamp: ts,
			Loops: map[string]CalibrationLoopReceipt{
				"routing": {
					Outcome:       routingOutcome,
					BeforeHash:    hashes["routing"],
					AfterHash:     nextRoutingHash,
					EvidenceCount: 12,
					Detail:        "ok",
				},
				"gate_threshold": {
					Outcome:       CalibrationOutcomeUpdated,
					BeforeHash:    hashes["gate_threshold"],
					AfterHash:     fmt.Sprintf("h-gate-%d", i+1),
					EvidenceCount: 12,
					Detail:        "ok",
				},
				"phase_cost": {
					Outcome:       CalibrationOutcomeUpdated,
					BeforeHash:    hashes["phase_cost"],
					AfterHash:     fmt.Sprintf("h-phase-%d", i+1),
					EvidenceCount: 12,
					Detail:        "ok",
				},
			},
		}
		if err := recordCalibrationReceiptAt(root, rec); err != nil {
			t.Fatalf("record receipt %s: %v", sid, err)
		}
		hashes["routing"] = nextRoutingHash
		hashes["gate_threshold"] = fmt.Sprintf("h-gate-%d", i+1)
		hashes["phase_cost"] = fmt.Sprintf("h-phase-%d", i+1)
	}
}

func TestCalibrationCompletenessDetectsDelayedBackfilledInternalAndTrailingOmissions(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)

	// 1. Delayed receipt hiding intervening completion B (Astra M1 / Opus M2):
	// Canonical: A@09:40, B@09:55 (missing receipt), C@10:55; receipts: A@10:00, C@11:00.
	t.Run("delayed_receipt_hides_intervening_B", func(t *testing.T) {
		root := t.TempDir()
		day := now.Add(-6 * time.Hour)
		seedCleanReceiptsAtTimes(t, root, []string{"A", "C"}, []time.Time{
			day.Add(60 * time.Minute),  // 10:00
			day.Add(120 * time.Minute), // 11:00
		}, false)
		expected := []ExpectedSprintRecord{
			{SprintID: "A", CompletedAt: day.Add(40 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
			{SprintID: "B", CompletedAt: day.Add(55 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
			{SprintID: "C", CompletedAt: day.Add(115 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
		}
		err := verifyCalibrationStreakCompleteAtTime(root, 2, expected, true, now)
		if err == nil || !strings.Contains(err.Error(), "B") {
			t.Fatalf("expected omission error naming B despite delayed receipt A, got: %v", err)
		}
	})

	// 2. Backfilled receipts all stamped later (Opus M2) missing s06:
	t.Run("backfilled_receipts_detect_missing_s06", func(t *testing.T) {
		root := t.TempDir()
		recorded := []string{"s01", "s02", "s03", "s04", "s05", "s07", "s08", "s09", "s10", "s11"}
		recTimes := make([]time.Time, len(recorded))
		for i := range recorded {
			// All receipts stamped within last hour (backfilled well after completions)
			recTimes[i] = now.Add(-time.Duration(20-i) * time.Minute)
		}
		seedCleanReceiptsAtTimes(t, root, recorded, recTimes, false)

		all11 := []string{"s01", "s02", "s03", "s04", "s05", "s06", "s07", "s08", "s09", "s10", "s11"}
		expected := make([]ExpectedSprintRecord, 0, len(all11))
		for i, sid := range all11 {
			expected = append(expected, ExpectedSprintRecord{
				SprintID:    sid,
				CompletedAt: now.Add(-time.Duration(48-i*2) * time.Hour).Format(time.RFC3339Nano),
				Status:      "completed",
			})
		}
		err := verifyCalibrationStreakCompleteAtTime(root, 10, expected, true, now)
		if err == nil || !strings.Contains(err.Error(), "s06") {
			t.Fatalf("expected backfilled completeness error naming s06, got: %v", err)
		}

		// Trailing omission s12 after s06 excluded -> caught!
		expected[5].Status = "excluded"
		expected[5].ExclusionReason = "remote-state-marker-no-local-receipt"
		withTail := append(append([]ExpectedSprintRecord{}, expected...), ExpectedSprintRecord{
			SprintID:    "s12",
			CompletedAt: now.Add(-1 * time.Minute).Format(time.RFC3339Nano),
			Status:      "completed",
		})
		err = verifyCalibrationStreakCompleteAtTime(root, 10, withTail, true, now)
		if err == nil || !strings.Contains(err.Error(), "s12") {
			t.Fatalf("expected trailing omission error naming s12, got: %v", err)
		}

		// Explicit exclusion with reason + prior sprint s00 before window -> PASSES!
		withPrior := append([]ExpectedSprintRecord{{
			SprintID:    "s00-prior",
			CompletedAt: now.Add(-72 * time.Hour).Format(time.RFC3339Nano),
			Status:      "completed",
		}}, expected...)
		if err := verifyCalibrationStreakCompleteAtTime(root, 10, withPrior, true, now); err != nil {
			t.Fatalf("expected explicit exclusion + prior sprint to pass, got: %v", err)
		}

		// Excluded without reason -> FAILS.
		badExcl := append([]ExpectedSprintRecord{}, expected...)
		badExcl[5].ExclusionReason = ""
		if err := verifyCalibrationStreakCompleteAtTime(root, 10, badExcl, true, now); err == nil {
			t.Fatalf("expected missing exclusion_reason to fail")
		}

		// Manual reset drops counter from 10 -> 0.
		if err := recordCalibrationManualAt(root, "routing", "manual-check", now); err != nil {
			t.Fatalf("record manual reset: %v", err)
		}
		afterReset, err := loadVerifiedCalibrationStreakAt(root)
		if err != nil || afterReset.AggregateCurrent != 0 {
			t.Fatalf("expected aggregate current 0 after manual reset, got %+v err=%v", afterReset, err)
		}
	})
}

func TestCalibrationRejectsFutureReceiptsAndReceiptsBeforeCompletion(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)

	// 1. Future-dated receipt rejected at record time (Opus M3).
	root := t.TempDir()
	futureRec := CalibrationReceipt{
		SessionID: "sess-fut",
		SprintID:  "s-fut",
		Host:      "test-host",
		Timestamp: now.Add(365 * 24 * time.Hour).Format(time.RFC3339Nano),
		Loops: map[string]CalibrationLoopReceipt{
			"routing":        {Outcome: CalibrationOutcomeUpdated, BeforeHash: "a", AfterHash: "b", EvidenceCount: 12, Detail: "ok"},
			"gate_threshold": {Outcome: CalibrationOutcomeUpdated, BeforeHash: "a", AfterHash: "b", EvidenceCount: 12, Detail: "ok"},
			"phase_cost":     {Outcome: CalibrationOutcomeUpdated, BeforeHash: "a", AfterHash: "b", EvidenceCount: 12, Detail: "ok"},
		},
	}
	if err := recordCalibrationReceiptAt(root, futureRec); err == nil || !strings.Contains(err.Error(), "future") {
		t.Fatalf("expected future receipt timestamp rejection, got: %v", err)
	}

	// 2. Receipt stamped BEFORE sprint's canonical completed_at rejected (Opus M3).
	root2 := t.TempDir()
	tCompleted := now.Add(-1 * time.Hour)
	seedCleanReceiptsAtTimes(t, root2, []string{"s1"}, []time.Time{tCompleted.Add(-10 * time.Minute)}, false)
	expected := []ExpectedSprintRecord{{
		SprintID:    "s1",
		CompletedAt: tCompleted.Format(time.RFC3339Nano),
		Status:      "completed",
	}}
	err := verifyCalibrationStreakCompleteAtTime(root2, 1, expected, true, now)
	if err == nil || !strings.Contains(err.Error(), "precedes") {
		t.Fatalf("expected receipt-before-completion rejection, got: %v", err)
	}

	// 3. Verify-side future-dated receipt (e.g. hand-written/backfilled file on disk) refused (Opus MT-1).
	root3 := t.TempDir()
	seedCleanReceiptsAtTimes(t, root3, []string{"s-disk-fut"}, []time.Time{now.Add(-10 * time.Minute)}, false)
	stFuture, err := loadVerifiedCalibrationStreakAt(root3)
	if err != nil {
		t.Fatalf("load state: %v", err)
	}
	stFuture.Receipts[0].Timestamp = now.Add(2 * time.Hour).Format(time.RFC3339Nano)
	_ = refreshCalibrationCache(&stFuture)
	expPast := []ExpectedSprintRecord{{
		SprintID:    "s-disk-fut",
		CompletedAt: now.Add(-1 * time.Hour).Format(time.RFC3339Nano),
		Status:      "completed",
	}}
	if err := verifyCalibrationCompletenessAt(stFuture, expPast, 1, true, now); err == nil || !strings.Contains(err.Error(), "future") {
		t.Fatalf("expected verify-side future receipt rejection, got: %v", err)
	}

	// 4. Verify-side future completed_at in expected-sprints refused (Opus MT-1).
	root4 := t.TempDir()
	seedCleanReceiptsAtTimes(t, root4, []string{"s-exp-fut"}, []time.Time{now.Add(-10 * time.Minute)}, false)
	expFuture := []ExpectedSprintRecord{{
		SprintID:    "s-exp-fut",
		CompletedAt: now.Add(2 * time.Hour).Format(time.RFC3339Nano),
		Status:      "completed",
	}}
	if err := verifyCalibrationStreakCompleteAtTime(root4, 1, expFuture, true, now); err == nil || !strings.Contains(err.Error(), "future") {
		t.Fatalf("expected verify-side future completed_at rejection, got: %v", err)
	}

	// 5. Reversed receipt order (B then A for canonical A then B, and reversed tie order) rejected (Astra M1).
	root5 := t.TempDir()
	seedCleanReceiptsAtTimes(t, root5, []string{"B", "A"}, []time.Time{now.Add(-2 * time.Hour), now.Add(-1 * time.Hour)}, false)
	expOrdered := []ExpectedSprintRecord{
		{SprintID: "A", CompletedAt: now.Add(-4 * time.Hour).Format(time.RFC3339Nano), Status: "completed"},
		{SprintID: "B", CompletedAt: now.Add(-3 * time.Hour).Format(time.RFC3339Nano), Status: "completed"},
	}
	if err := verifyCalibrationStreakCompleteAtTime(root5, 2, expOrdered, true, now); err == nil || !strings.Contains(err.Error(), "order mismatch") {
		t.Fatalf("expected positional order mismatch rejection for B->A, got: %v", err)
	}
	expTied := []ExpectedSprintRecord{
		{SprintID: "A", CompletedAt: now.Add(-4 * time.Hour).Format(time.RFC3339Nano), Status: "completed"},
		{SprintID: "B", CompletedAt: now.Add(-4 * time.Hour).Format(time.RFC3339Nano), Status: "completed"},
	}
	if err := verifyCalibrationStreakCompleteAtTime(root5, 2, expTied, true, now); err == nil || !strings.Contains(err.Error(), "order mismatch") {
		t.Fatalf("expected positional tie-order mismatch rejection for B->A, got: %v", err)
	}
}

func TestCalibrationExpectedSprintsStrictParserAndCLIFlagWiring(t *testing.T) {
	dir := t.TempDir()
	// Strict JSON checks including case-insensitive duplicate keys & non-canonical case (Astra M2, Opus ADV).
	cases := []struct {
		name string
		body string
	}{
		{"empty", "   "},
		{"null", "null"},
		{"empty_array", "[]"},
		{"duplicate_key", `[{"sprint_id":"s1","sprint_id":"s2","completed_at":"2026-12-17T00:00:00Z","status":"completed"}]`},
		{"mixed_case_dup_sprint_id", `[{"sprint_id":"b","SPRINT_ID":"a","completed_at":"2026-12-17T00:00:00Z","status":"completed"}]`},
		{"mixed_case_dup_status", `[{"sprint_id":"s1","completed_at":"2026-12-17T00:00:00Z","status":"completed","Status":"excluded"}]`},
		{"non_canonical_case", `[{"Sprint_ID":"s1","completed_at":"2026-12-17T00:00:00Z","status":"completed"}]`},
		{"trailing_json", `[{"sprint_id":"s1","completed_at":"2026-12-17T00:00:00Z","status":"completed"}]{}`},
		{"unknown_field", `[{"sprint_id":"s1","completed_at":"2026-12-17T00:00:00Z","status":"completed","extra":"1"}]`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			p := filepath.Join(dir, tc.name+".json")
			if err := os.WriteFile(p, []byte(tc.body), 0o600); err != nil {
				t.Fatalf("write: %v", err)
			}
			if _, err := readExpectedSprintRecords(p); err == nil {
				t.Fatalf("expected strict parser rejection for %s", tc.name)
			}
		})
	}

	// Size limit enforcement (Opus M4).
	bigPath := filepath.Join(dir, "oversized.json")
	_ = os.WriteFile(bigPath, []byte(`[{"sprint_id":"`+strings.Repeat("x", 200)+`","completed_at":"2026-12-17T00:00:00Z","status":"completed"}]`), 0o600)
	if _, err := readExpectedSprintRecordsLimit(bigPath, 100); err == nil || !strings.Contains(err.Error(), "exceeds") {
		t.Fatalf("expected size-limit rejection, got: %v", err)
	}

	// CLI-level wiring test via cmdCalibrationStreak (kills mutants dropping --expected-sprints or --require-active-consumption, Opus M4).
	now := time.Now().UTC().Truncate(time.Second)
	root := t.TempDir()
	sprints := []string{"c1", "c2"}
	times := []time.Time{now.Add(-2 * time.Hour), now.Add(-1 * time.Hour)}
	seedCleanReceiptsAtTimes(t, root, sprints, times, true) // routing is all valid_noop!

	// Expected file with missing c_gap
	expGapPath := filepath.Join(dir, "exp-gap.json")
	rawGap, _ := json.Marshal([]ExpectedSprintRecord{
		{SprintID: "c1", CompletedAt: times[0].Add(-5 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
		{SprintID: "c_gap", CompletedAt: times[0].Add(10 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
		{SprintID: "c2", CompletedAt: times[1].Add(-5 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
	})
	_ = os.WriteFile(expGapPath, rawGap, 0o600)

	// CLI MUST fail on --expected-sprints omission
	err := cmdCalibrationStreak([]string{"verify", "--root=" + root, "--target=2", "--expected-sprints=" + expGapPath})
	if err == nil || !strings.Contains(err.Error(), "c_gap") {
		t.Fatalf("CLI verify failed to enforce --expected-sprints: got %v", err)
	}

	// Duplicate sprint_id in expected file MUST fail via CLI
	expDupPath := filepath.Join(dir, "exp-dup.json")
	rawDup, _ := json.Marshal([]ExpectedSprintRecord{
		{SprintID: "c1", CompletedAt: times[0].Add(-5 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
		{SprintID: "c1", CompletedAt: times[1].Add(-5 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
	})
	_ = os.WriteFile(expDupPath, rawDup, 0o600)
	err = cmdCalibrationStreak([]string{"verify", "--root=" + root, "--target=2", "--expected-sprints=" + expDupPath})
	if err == nil || !strings.Contains(err.Error(), "duplicate") {
		t.Fatalf("CLI verify failed to reject duplicate sprint_id: got %v", err)
	}

	// Clean expected file without --require-active-consumption passes; WITH --require-active-consumption FAILS on all-noop routing!
	expOKPath := filepath.Join(dir, "exp-ok.json")
	rawOK, _ := json.Marshal([]ExpectedSprintRecord{
		{SprintID: "c1", CompletedAt: times[0].Add(-5 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
		{SprintID: "c2", CompletedAt: times[1].Add(-5 * time.Minute).Format(time.RFC3339Nano), Status: "completed"},
	})
	_ = os.WriteFile(expOKPath, rawOK, 0o600)
	if err := cmdCalibrationStreak([]string{"verify", "--root=" + root, "--target=2", "--expected-sprints=" + expOKPath}); err != nil {
		t.Fatalf("CLI verify without --require-active-consumption failed unexpectedly: %v", err)
	}
	err = cmdCalibrationStreak([]string{"verify", "--root=" + root, "--target=2", "--expected-sprints=" + expOKPath, "--require-active-consumption"})
	if err == nil || !strings.Contains(err.Error(), "routing") {
		t.Fatalf("CLI verify failed to enforce --require-active-consumption: got %v", err)
	}
}
