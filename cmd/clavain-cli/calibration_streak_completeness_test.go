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

func seedCleanReceipts(t *testing.T, root string, sprintIDs []string, base time.Time, allNoopRouting bool) {
	t.Helper()
	hashes := map[string]string{
		"routing":        "h-routing-0",
		"gate_threshold": "h-gate-0",
		"phase_cost":     "h-phase-0",
	}
	for i, sid := range sprintIDs {
		ts := base.Add(time.Duration(i+1) * time.Hour).UTC().Format(time.RFC3339Nano)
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

func TestCalibrationCompletenessDetectsSkippedSprintAndManualReset(t *testing.T) {
	root := t.TempDir()
	base := time.Now().UTC().Add(-24 * time.Hour)

	// Record 10 sprints (s01..s05, s07..s11) — sprint s06 silently dropped its receipt!
	recorded := []string{"s01", "s02", "s03", "s04", "s05", "s07", "s08", "s09", "s10", "s11"}
	seedCleanReceipts(t, root, recorded, base, false)

	// Without completeness check, baseline verify passes (10/10 recorded receipts).
	if err := verifyCalibrationStreakAt(root, 10); err != nil {
		t.Fatalf("baseline verify failed unexpectedly: %v", err)
	}

	// Build independent expected list containing ALL 11 completed sprints (including s06).
	all11 := []string{"s01", "s02", "s03", "s04", "s05", "s06", "s07", "s08", "s09", "s10", "s11"}
	expectedMissing := make([]ExpectedSprintRecord, 0, len(all11))
	for i, sid := range all11 {
		expectedMissing = append(expectedMissing, ExpectedSprintRecord{
			SprintID:    sid,
			CompletedAt: base.Add(time.Duration(i+1) * time.Hour).UTC().Format(time.RFC3339Nano),
			Status:      "completed",
		})
	}

	// Must FAIL naming s06!
	err := verifyCalibrationStreakCompleteAt(root, 10, expectedMissing, true)
	if err == nil || !strings.Contains(err.Error(), "s06") {
		t.Fatalf("expected completeness error naming s06, got: %v", err)
	}

	// Also detects a trailing sprint s12 that completed after the 10th receipt with no receipt!
	expectedTailMissing := append([]ExpectedSprintRecord{}, expectedMissing...)
	expectedTailMissing[5].Status = "excluded"
	expectedTailMissing[5].ExclusionReason = "remote-marker-no-local-receipt"
	expectedTailMissing = append(expectedTailMissing, ExpectedSprintRecord{
		SprintID:    "s12",
		CompletedAt: base.Add(15 * time.Hour).UTC().Format(time.RFC3339Nano),
		Status:      "completed",
	})
	err = verifyCalibrationStreakCompleteAt(root, 10, expectedTailMissing, true)
	if err == nil || !strings.Contains(err.Error(), "s12") {
		t.Fatalf("expected completeness error naming trailing s12, got: %v", err)
	}

	// Explicit dated exclusion for s06 with reason -> PASSES (also ignores s00 before windowStart).
	expectedExcluded := append([]ExpectedSprintRecord{{
		SprintID:    "s00-prior",
		CompletedAt: base.Add(-2 * time.Hour).UTC().Format(time.RFC3339Nano),
		Status:      "completed",
	}}, expectedMissing...)
	expectedExcluded[6].Status = "excluded"
	expectedExcluded[6].ExclusionReason = "remote-state-marker-no-local-receipt"
	if err := verifyCalibrationStreakCompleteAt(root, 10, expectedExcluded, true); err != nil {
		t.Fatalf("expected explicit exclusion to pass, got: %v", err)
	}

	// Unrelated/empty expected list missing qualifying window receipts -> FAILS.
	err = verifyCalibrationStreakCompleteAt(root, 10, []ExpectedSprintRecord{{
		SprintID:    "unrelated-1",
		CompletedAt: base.Add(-5 * time.Hour).UTC().Format(time.RFC3339Nano),
		Status:      "completed",
	}}, true)
	if err == nil || !strings.Contains(err.Error(), "not marked completed") {
		t.Fatalf("expected unverified receipt error for unrelated expected list, got: %v", err)
	}

	// Excluded without reason -> FAILS.
	expectedBadExcl := make([]ExpectedSprintRecord, len(expectedExcluded))
	copy(expectedBadExcl, expectedExcluded)
	expectedBadExcl[6].ExclusionReason = ""
	if err := verifyCalibrationStreakCompleteAt(root, 10, expectedBadExcl, true); err == nil {
		t.Fatalf("expected missing exclusion_reason to fail")
	}

	// Manual calibration reset drops counter from 10 -> 0 cleanly (M3 counter-movement test).
	if err := recordCalibrationManualAt(root, "routing", "manual-check", time.Now().UTC()); err != nil {
		t.Fatalf("record manual reset: %v", err)
	}
	afterReset, err := loadVerifiedCalibrationStreakAt(root)
	if err != nil {
		t.Fatalf("load after reset: %v", err)
	}
	if afterReset.AggregateCurrent != 0 {
		t.Fatalf("expected aggregate current 0 after manual reset, got %d", afterReset.AggregateCurrent)
	}
}

func TestCalibrationCompletenessRejectsAllValidNoopWhenActiveConsumptionRequired(t *testing.T) {
	root := t.TempDir()
	base := time.Now().UTC().Add(-24 * time.Hour)
	sprints := []string{"n01", "n02", "n03", "n04", "n05", "n06", "n07", "n08", "n09", "n10"}
	seedCleanReceipts(t, root, sprints, base, true)

	expected := make([]ExpectedSprintRecord, 0, len(sprints))
	for i, sid := range sprints {
		expected = append(expected, ExpectedSprintRecord{
			SprintID:    sid,
			CompletedAt: base.Add(time.Duration(i+1) * time.Hour).UTC().Format(time.RFC3339Nano),
			Status:      "completed",
		})
	}
	if err := verifyCalibrationStreakCompleteAt(root, 10, expected, false); err != nil {
		t.Fatalf("expected pass without active-consumption requirement, got: %v", err)
	}
	err := verifyCalibrationStreakCompleteAt(root, 10, expected, true)
	if err == nil || !strings.Contains(err.Error(), "routing") {
		t.Fatalf("expected active-consumption failure for all-noop routing loop, got: %v", err)
	}
}

func TestCalibrationExpectedSprintsFileStrictParsing(t *testing.T) {
	dir := t.TempDir()
	cases := []struct {
		name string
		body string
	}{
		{"empty", "   "},
		{"null", "null"},
		{"empty_array", "[]"},
		{"duplicate_key", `[{"sprint_id":"s1","sprint_id":"s2","completed_at":"2026-12-17T00:00:00Z","status":"completed"}]`},
		{"trailing_json", `[{"sprint_id":"s1","completed_at":"2026-12-17T00:00:00Z","status":"completed"}]{}`},
		{"unknown_field", `[{"sprint_id":"s1","completed_at":"2026-12-17T00:00:00Z","status":"completed","extra":1}]`},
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

	// Valid roundtrip via CLI helper path
	validPath := filepath.Join(dir, "valid.json")
	raw, _ := json.Marshal([]ExpectedSprintRecord{{
		SprintID:    "s1",
		CompletedAt: "2026-12-17T00:00:00Z",
		Status:      "completed",
	}})
	if err := os.WriteFile(validPath, raw, 0o600); err != nil {
		t.Fatalf("write valid: %v", err)
	}
	recs, err := readExpectedSprintRecords(validPath)
	if err != nil || len(recs) != 1 || recs[0].SprintID != "s1" {
		t.Fatalf("expected valid parse, got recs=%v err=%v", recs, err)
	}
}
