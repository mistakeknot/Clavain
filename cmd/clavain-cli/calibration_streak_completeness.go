package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"sort"
	"strings"
	"time"
)

const (
	maxExpectedSprintsBytes   = 8 << 20 // 8 MiB safety cap
	maxFutureReceiptClockSkew = 5 * time.Minute
)

var allowedExpectedSprintKeys = map[string]struct{}{
	"sprint_id":        {},
	"completed_at":     {},
	"status":           {},
	"exclusion_reason": {},
}

// ExpectedSprintRecord represents one independently observed completed or
// explicitly excluded sprint from Intercore / canonical Beads, used to close
// the calibration-streak omission-blindness gap (M3).
type ExpectedSprintRecord struct {
	SprintID        string `json:"sprint_id"`
	CompletedAt     string `json:"completed_at"`
	Status          string `json:"status"` // "completed" or "excluded"
	ExclusionReason string `json:"exclusion_reason,omitempty"`
}

func readExpectedSprintRecords(path string) ([]ExpectedSprintRecord, error) {
	return readExpectedSprintRecordsLimit(path, maxExpectedSprintsBytes)
}

func readExpectedSprintRecordsLimit(path string, maxBytes int64) ([]ExpectedSprintRecord, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("calibration-streak verify: open expected-sprints %s: %w", path, err)
	}
	defer f.Close()

	raw, err := io.ReadAll(io.LimitReader(f, maxBytes+1))
	if err != nil {
		return nil, fmt.Errorf("calibration-streak verify: read expected-sprints %s: %w", path, err)
	}
	if int64(len(raw)) > maxBytes {
		return nil, fmt.Errorf("calibration-streak verify: expected-sprints %s exceeds %d bytes", path, maxBytes)
	}
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return nil, errors.New("calibration-streak verify: expected-sprints file is empty or null")
	}

	// Reject exact/case-insensitive duplicate keys AND non-canonical key spellings
	// before Go's case-insensitive struct decoder runs (M2).
	if err := validateExpectedSprintJSONStrict(trimmed); err != nil {
		return nil, fmt.Errorf("calibration-streak verify: expected-sprints JSON: %w", err)
	}

	dec := json.NewDecoder(bytes.NewReader(trimmed))
	dec.DisallowUnknownFields()
	var records []ExpectedSprintRecord
	if err := dec.Decode(&records); err != nil {
		return nil, fmt.Errorf("calibration-streak verify: parse expected-sprints JSON: %w", err)
	}
	var trailing any
	if err := dec.Decode(&trailing); err != io.EOF {
		if err == nil {
			return nil, errors.New("calibration-streak verify: expected-sprints file has trailing JSON value")
		}
		return nil, fmt.Errorf("calibration-streak verify: expected-sprints trailing data: %w", err)
	}
	if len(records) == 0 {
		return nil, errors.New("calibration-streak verify: expected-sprints list must not be empty")
	}
	return records, nil
}

func validateExpectedSprintJSONStrict(raw []byte) error {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	tok, err := dec.Token()
	if err != nil {
		return err
	}
	delim, ok := tok.(json.Delim)
	if !ok || delim != '[' {
		return errors.New("expected top-level JSON array")
	}
	for dec.More() {
		elemTok, err := dec.Token()
		if err != nil {
			return err
		}
		elemDelim, ok := elemTok.(json.Delim)
		if !ok || elemDelim != '{' {
			return errors.New("expected JSON object element in expected-sprints array")
		}
		seenLower := make(map[string]string)
		for dec.More() {
			keyTok, err := dec.Token()
			if err != nil {
				return err
			}
			key, ok := keyTok.(string)
			if !ok {
				return errors.New("expected string key in JSON object")
			}
			if _, allowed := allowedExpectedSprintKeys[key]; !allowed {
				return fmt.Errorf("disallowed or non-canonical key %q (exact lowercase schema keys required)", key)
			}
			lower := strings.ToLower(key)
			if prev, dup := seenLower[lower]; dup {
				return fmt.Errorf("duplicate JSON key %q (conflicts with %q)", key, prev)
			}
			seenLower[lower] = key
			// Values in ExpectedSprintRecord must be strings (reject nested structures / null).
			valTok, err := dec.Token()
			if err != nil {
				return err
			}
			if _, isStr := valTok.(string); !isStr {
				return fmt.Errorf("field %q must be a string", key)
			}
		}
		if _, err := dec.Token(); err != nil { // closing '}'
			return err
		}
	}
	if _, err := dec.Token(); err != nil { // closing ']'
		return err
	}
	return nil
}

// verifyCalibrationStreakCompleteAt verifies the receipt streak AND optional
// completeness / active-consumption predicates under a single file lock.
func verifyCalibrationStreakCompleteAt(root string, target int, expected []ExpectedSprintRecord, requireActiveConsumption bool) error {
	return verifyCalibrationStreakCompleteAtTime(root, target, expected, requireActiveConsumption, time.Now().UTC())
}

func verifyCalibrationStreakCompleteAtTime(root string, target int, expected []ExpectedSprintRecord, requireActiveConsumption bool, now time.Time) error {
	if target < 1 {
		return fmt.Errorf("calibration-streak verify: target must be positive, got %d", target)
	}
	return withCalibrationStreakLock(root, func() error {
		state, migrated, err := loadCalibrationStreakUnlocked(root, now)
		if err != nil {
			return err
		}
		if migrated {
			if err := saveCalibrationStreakUnlocked(root, state); err != nil {
				return err
			}
		}
		if err := validateCalibrationCache(state); err != nil {
			return err
		}
		if state.AggregateCurrent < target {
			return fmt.Errorf("calibration-streak verify: proof is %d/%d; %d more evidence-qualified sprints required", state.AggregateCurrent, target, target-state.AggregateCurrent)
		}
		for _, loop := range calibrationLoopNames {
			if state.Loops[loop].Current < target {
				return fmt.Errorf("calibration-streak verify: %s proof is %d/%d", loop, state.Loops[loop].Current, target)
			}
		}
		if expected != nil || requireActiveConsumption {
			return verifyCalibrationCompletenessAt(state, expected, target, requireActiveConsumption, now)
		}
		return nil
	})
}

func verifyCalibrationCompleteness(
	state CalibrationStreakState,
	expected []ExpectedSprintRecord,
	target int,
	requireActiveConsumption bool,
) error {
	return verifyCalibrationCompletenessAt(state, expected, target, requireActiveConsumption, time.Now().UTC())
}

// verifyCalibrationCompletenessAt closes the NextSequence++ omission gap using
// canonical sprint completion order (never delayed receipt timestamps):
//  1. Every receipt in the active qualifying window must have a non-future timestamp
//     and (when expected is provided) must not precede its canonical completed_at.
//  2. Sorting all non-excluded "completed" records in expected by (completed_at, sprint_id),
//     the trailing `target` canonical completed sprints MUST form an exact 1-to-1 match
//     with the active `target` qualifying receipts (so delayed, backfilled, internal,
//     or trailing omitted sprints can never be skipped).
//  3. When requireActiveConsumption is true, each calibration loop must show at least
//     one "updated" outcome inside the active qualifying window.
func verifyCalibrationCompletenessAt(
	state CalibrationStreakState,
	expected []ExpectedSprintRecord,
	target int,
	requireActiveConsumption bool,
	now time.Time,
) error {
	if target < 1 {
		return fmt.Errorf("calibration-streak verify: target must be positive, got %d", target)
	}
	if err := validateCalibrationCache(state); err != nil {
		return err
	}
	if state.AggregateCurrent < target {
		return fmt.Errorf("calibration-streak verify: proof is %d/%d; %d more evidence-qualified sprints required", state.AggregateCurrent, target, target-state.AggregateCurrent)
	}

	sortedReceipts := make([]CalibrationReceipt, len(state.Receipts))
	copy(sortedReceipts, state.Receipts)
	sort.Slice(sortedReceipts, func(i, j int) bool { return sortedReceipts[i].Sequence < sortedReceipts[j].Sequence })
	if len(sortedReceipts) < target {
		return fmt.Errorf("calibration-streak verify: only %d receipts present for target %d", len(sortedReceipts), target)
	}

	window := sortedReceipts[len(sortedReceipts)-target:]
	windowBySprint := make(map[string]CalibrationReceipt, len(window))
	receiptTimes := make(map[string]time.Time, len(window))
	maxAllowedTs := now.UTC().Add(maxFutureReceiptClockSkew)

	for _, r := range window {
		ts, err := time.Parse(time.RFC3339Nano, r.Timestamp)
		if err != nil {
			return fmt.Errorf("calibration-streak verify: invalid receipt timestamp %q: %w", r.Timestamp, err)
		}
		if ts.UTC().After(maxAllowedTs) {
			return fmt.Errorf("calibration-streak verify: receipt for sprint %q has future timestamp %s (now=%s)", r.SprintID, r.Timestamp, now.UTC().Format(time.RFC3339))
		}
		windowBySprint[r.SprintID] = r
		receiptTimes[r.SprintID] = ts.UTC()
	}

	if expected != nil {
		if len(expected) == 0 {
			return errors.New("calibration-streak verify: expected-sprints list must not be empty")
		}
		type parsedExpected struct {
			id          string
			completedAt time.Time
			status      string
		}
		seenExpected := make(map[string]parsedExpected, len(expected))
		completed := make([]parsedExpected, 0, len(expected))

		for idx, rec := range expected {
			id := strings.TrimSpace(rec.SprintID)
			if id == "" {
				return fmt.Errorf("calibration-streak verify: expected-sprints[%d] missing sprint_id", idx)
			}
			if _, dup := seenExpected[id]; dup {
				return fmt.Errorf("calibration-streak verify: duplicate expected sprint_id %q", id)
			}
			completedAt, err := time.Parse(time.RFC3339Nano, strings.TrimSpace(rec.CompletedAt))
			if err != nil {
				return fmt.Errorf("calibration-streak verify: expected sprint %q invalid completed_at: %w", id, err)
			}
			if completedAt.UTC().After(maxAllowedTs) {
				return fmt.Errorf("calibration-streak verify: expected sprint %q has future completed_at %s", id, rec.CompletedAt)
			}
			pe := parsedExpected{id: id, completedAt: completedAt.UTC(), status: rec.Status}
			seenExpected[id] = pe

			switch rec.Status {
			case "excluded":
				if strings.TrimSpace(rec.ExclusionReason) == "" {
					return fmt.Errorf("calibration-streak verify: excluded sprint %q requires non-empty exclusion_reason", id)
				}
			case "completed":
				completed = append(completed, pe)
			default:
				return fmt.Errorf("calibration-streak verify: expected sprint %q has invalid status %q (want completed or excluded)", id, rec.Status)
			}
		}

		// Deterministic canonical completion order: (completed_at ASC, sprint_id ASC).
		sort.Slice(completed, func(i, j int) bool {
			if completed[i].completedAt.Equal(completed[j].completedAt) {
				return completed[i].id < completed[j].id
			}
			return completed[i].completedAt.Before(completed[j].completedAt)
		})

		if len(completed) < target {
			return fmt.Errorf("calibration-streak verify: expected-sprints has only %d non-excluded completed sprint(s) for target %d", len(completed), target)
		}

		// Every receipt in the qualifying window must appear in expected as "completed"
		// and its receipt timestamp must not precede canonical completion time.
		var unverifiedReceipts []string
		for sid, rts := range receiptTimes {
			expRec, ok := seenExpected[sid]
			if !ok || expRec.status != "completed" {
				unverifiedReceipts = append(unverifiedReceipts, sid)
				continue
			}
			if rts.Before(expRec.completedAt) {
				return fmt.Errorf("calibration-streak verify: receipt for sprint %q timestamp %s precedes canonical completed_at %s",
					sid, rts.Format(time.RFC3339Nano), expRec.completedAt.Format(time.RFC3339Nano))
			}
		}
		if len(unverifiedReceipts) > 0 {
			sort.Strings(unverifiedReceipts)
			return fmt.Errorf("calibration-streak verify: qualifying receipt sprint(s) not marked completed in expected-sprints: %s", strings.Join(unverifiedReceipts, ", "))
		}

		// Canonical trailing `target` non-excluded completed sprints MUST match the
		// active qualifying receipt window both in membership AND positional sequence order
		// (closing delayed, backfilled, internal, trailing, and reversed-order B->A gaps, M1).
		canonicalTail := completed[len(completed)-target:]
		var missingSprints []string
		for _, pe := range canonicalTail {
			if _, ok := windowBySprint[pe.id]; !ok {
				missingSprints = append(missingSprints, pe.id)
			}
		}
		if len(missingSprints) > 0 {
			sort.Strings(missingSprints)
			return fmt.Errorf("calibration-streak verify: incomplete proof window — %d completed sprint(s) in trailing canonical %d-sprint window missing receipts: %s",
				len(missingSprints), target, strings.Join(missingSprints, ", "))
		}
		for i, pe := range canonicalTail {
			if window[i].SprintID != pe.id {
				return fmt.Errorf("calibration-streak verify: receipt sequence order mismatch at position %d: got sprint %q, expected canonical sprint %q",
					i, window[i].SprintID, pe.id)
			}
		}
	}

	if requireActiveConsumption {
		for _, loop := range calibrationLoopNames {
			updatedCount := 0
			for _, r := range window {
				if r.Loops[loop].Outcome == CalibrationOutcomeUpdated {
					updatedCount++
				}
			}
			if updatedCount == 0 {
				return fmt.Errorf("calibration-streak verify: loop %q has 0 'updated' outcomes across the %d-sprint window (valid_noop alone does not prove active consumption)", loop, target)
			}
		}
	}

	return nil
}
