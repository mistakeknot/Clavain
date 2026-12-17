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

const maxExpectedSprintsBytes = 8 << 20 // 8 MiB safety cap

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
	f, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("calibration-streak verify: open expected-sprints %s: %w", path, err)
	}
	defer f.Close()

	raw, err := io.ReadAll(io.LimitReader(f, maxExpectedSprintsBytes+1))
	if err != nil {
		return nil, fmt.Errorf("calibration-streak verify: read expected-sprints %s: %w", path, err)
	}
	if len(raw) > maxExpectedSprintsBytes {
		return nil, fmt.Errorf("calibration-streak verify: expected-sprints %s exceeds %d bytes", path, maxExpectedSprintsBytes)
	}
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return nil, errors.New("calibration-streak verify: expected-sprints file is empty or null")
	}

	// Reject duplicate keys anywhere in the JSON document before decoding.
	if err := rejectDuplicateJSONKeys(trimmed); err != nil {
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

func rejectDuplicateJSONKeys(raw []byte) error {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	return checkJSONValueNoDupKeys(dec)
}

func checkJSONValueNoDupKeys(dec *json.Decoder) error {
	tok, err := dec.Token()
	if err != nil {
		return err
	}
	delim, ok := tok.(json.Delim)
	if !ok {
		return nil
	}
	switch delim {
	case '{':
		seen := make(map[string]struct{})
		for dec.More() {
			keyTok, err := dec.Token()
			if err != nil {
				return err
			}
			key, ok := keyTok.(string)
			if !ok {
				return errors.New("expected string key in JSON object")
			}
			if _, dup := seen[key]; dup {
				return fmt.Errorf("duplicate JSON key %q", key)
			}
			seen[key] = struct{}{}
			if err := checkJSONValueNoDupKeys(dec); err != nil {
				return err
			}
		}
		_, err := dec.Token() // closing '}'
		return err
	case '[':
		for dec.More() {
			if err := checkJSONValueNoDupKeys(dec); err != nil {
				return err
			}
		}
		_, err := dec.Token() // closing ']'
		return err
	default:
		return nil
	}
}

// verifyCalibrationStreakCompleteAt verifies the receipt streak AND optional
// completeness / active-consumption predicates under a single file lock.
func verifyCalibrationStreakCompleteAt(root string, target int, expected []ExpectedSprintRecord, requireActiveConsumption bool) error {
	if target < 1 {
		return fmt.Errorf("calibration-streak verify: target must be positive, got %d", target)
	}
	return withCalibrationStreakLock(root, func() error {
		state, migrated, err := loadCalibrationStreakUnlocked(root, time.Now().UTC())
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
			return verifyCalibrationCompleteness(state, expected, target, requireActiveConsumption)
		}
		return nil
	})
}

// verifyCalibrationCompleteness closes the NextSequence++ omission gap:
// every eligible completed sprint at or after the start of the active
// qualifying window must have either a recorded receipt in that window or a
// dated explicit exclusion reason. When expected is non-nil, every receipt in
// the active qualifying window must also appear in expected as "completed".
// When requireActiveConsumption is true, each calibration loop must show at
// least one "updated" outcome inside the active qualifying window rather than
// passing on valid_noop sentinels alone.
func verifyCalibrationCompleteness(
	state CalibrationStreakState,
	expected []ExpectedSprintRecord,
	target int,
	requireActiveConsumption bool,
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
	var windowStart time.Time
	for i, r := range window {
		ts, err := time.Parse(time.RFC3339Nano, r.Timestamp)
		if err != nil {
			return fmt.Errorf("calibration-streak verify: invalid receipt timestamp %q: %w", r.Timestamp, err)
		}
		if i == 0 || ts.Before(windowStart) {
			windowStart = ts
		}
		windowBySprint[r.SprintID] = r
	}

	if expected != nil {
		if len(expected) == 0 {
			return errors.New("calibration-streak verify: expected-sprints list must not be empty")
		}
		seenExpected := make(map[string]ExpectedSprintRecord, len(expected))
		var missingSprints []string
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
			rec.SprintID = id
			seenExpected[id] = rec

			switch rec.Status {
			case "excluded":
				if strings.TrimSpace(rec.ExclusionReason) == "" {
					return fmt.Errorf("calibration-streak verify: excluded sprint %q requires non-empty exclusion_reason", id)
				}
			case "completed":
				if completedAt.Before(windowStart) {
					continue
				}
				if _, ok := windowBySprint[id]; !ok {
					missingSprints = append(missingSprints, id)
				}
			default:
				return fmt.Errorf("calibration-streak verify: expected sprint %q has invalid status %q (want completed or excluded)", id, rec.Status)
			}
		}

		if len(missingSprints) > 0 {
			sort.Strings(missingSprints)
			return fmt.Errorf("calibration-streak verify: incomplete proof window — %d completed sprint(s) missing receipts: %s", len(missingSprints), strings.Join(missingSprints, ", "))
		}

		// Also verify every receipt in the qualifying window corresponds to a
		// completed sprint in the expected canonical list (blocks fabricated IDs
		// or passing an unrelated expected-sprints file).
		var unverifiedReceipts []string
		for sid := range windowBySprint {
			expRec, ok := seenExpected[sid]
			if !ok || expRec.Status != "completed" {
				unverifiedReceipts = append(unverifiedReceipts, sid)
			}
		}
		if len(unverifiedReceipts) > 0 {
			sort.Strings(unverifiedReceipts)
			return fmt.Errorf("calibration-streak verify: qualifying receipt sprint(s) not marked completed in expected-sprints: %s", strings.Join(unverifiedReceipts, ", "))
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
