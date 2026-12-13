package main

import (
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"sort"
	"time"
)

// addCompletedStep appends step to ckpt.CompletedSteps if not already present.
// Returns the updated Checkpoint (value semantics).
func addCompletedStep(ckpt Checkpoint, step string) Checkpoint {
	for _, s := range ckpt.CompletedSteps {
		if s == step {
			return ckpt
		}
	}
	ckpt.CompletedSteps = append(ckpt.CompletedSteps, step)
	sort.Strings(ckpt.CompletedSteps)
	return ckpt
}

// addKeyDecision appends a key decision, deduplicates, and keeps the last 5.
func addKeyDecision(ckpt Checkpoint, decision string) Checkpoint {
	for _, d := range ckpt.KeyDecisions {
		if d == decision {
			return ckpt
		}
	}
	ckpt.KeyDecisions = append(ckpt.KeyDecisions, decision)
	sort.Strings(ckpt.KeyDecisions)
	if len(ckpt.KeyDecisions) > 5 {
		ckpt.KeyDecisions = ckpt.KeyDecisions[len(ckpt.KeyDecisions)-5:]
	}
	return ckpt
}

// readCheckpoint reads the checkpoint from ic state for the given run ID.
// Returns an empty Checkpoint if not found.
func readCheckpoint(runID string) Checkpoint {
	out, err := runIC("state", "get", "checkpoint", runID)
	if err != nil || len(out) == 0 {
		return Checkpoint{}
	}
	var ckpt Checkpoint
	if err := json.Unmarshal(out, &ckpt); err != nil {
		return Checkpoint{}
	}
	return ckpt
}

// cmdCheckpointWrite writes or updates a checkpoint after a sprint step completes.
// Args: bead_id phase step plan_path [key_decision]
func cmdCheckpointWrite(args []string) error {
	if len(args) < 3 {
		return fmt.Errorf("usage: checkpoint-write <bead_id> <phase> <step> [plan_path] [key_decision]")
	}
	beadID := args[0]
	phase := args[1]
	step := args[2]
	planPath := ""
	if len(args) > 3 {
		planPath = args[3]
	}
	keyDecision := ""
	if len(args) > 4 {
		keyDecision = args[4]
	}

	// Get git SHA
	gitSHA := "unknown"
	if out, err := runGit("rev-parse", "HEAD"); err == nil {
		gitSHA = string(out)
	}

	timestamp := time.Now().UTC().Format("2006-01-02T15:04:05Z")

	// Resolve run ID — if unavailable, silently succeed (matches bash return 0)
	runID, err := resolveRunID(beadID)
	if err != nil {
		return nil
	}

	// Read existing checkpoint
	ckpt := readCheckpoint(runID)

	// Merge fields
	ckpt.Bead = beadID
	ckpt.Phase = phase
	if planPath != "" {
		ckpt.PlanPath = planPath
	}
	ckpt.GitSHA = gitSHA
	ckpt.UpdatedAt = timestamp

	// Add completed step (deduplicated)
	ckpt = addCompletedStep(ckpt, step)

	// Add key decision if provided (deduplicated, keep last 5)
	if keyDecision != "" {
		ckpt = addKeyDecision(ckpt, keyDecision)
	}

	// Serialize and write
	data, err := json.Marshal(ckpt)
	if err != nil {
		return fmt.Errorf("marshal checkpoint: %w", err)
	}

	// Write via ic state set checkpoint <run_id> — pipe JSON on stdin
	writeICState("checkpoint", runID, string(data))
	return nil
}

// lookupCheckpoint reads the explicit bead's run when it resolves. It uses the
// current run only when there is no explicit run ID.
func lookupCheckpoint(args []string) *Checkpoint {
	if !icAvailable() {
		return nil
	}

	var runID string
	if len(args) > 0 && args[0] != "" {
		runID, _ = resolveRunID(args[0])
	}
	if runID == "" {
		dir, err := os.Getwd()
		if err != nil {
			return nil
		}
		out, err := runIC("run", "current", "--project="+dir)
		if err != nil || len(out) == 0 {
			return nil
		}
		runID = string(out)
	}

	ckpt := readCheckpoint(runID)
	if ckpt.Bead == "" && ckpt.Phase == "" {
		return nil
	}
	return &ckpt
}

// cmdCheckpointRead outputs the checkpoint for an optional bead_id, or "{}".
func cmdCheckpointRead(args []string) error {
	ckpt := lookupCheckpoint(args)
	if ckpt == nil {
		fmt.Println("{}")
		return nil
	}
	data, _ := json.Marshal(ckpt) // Checkpoint contains only strings and string slices.
	fmt.Println(string(data))
	return nil
}

// cmdCheckpointValidate compares the checkpoint git SHA against current HEAD.
// A mismatch warns on stderr and exits 0.
func cmdCheckpointValidate(args []string) error {
	ckpt := lookupCheckpoint(args)
	if ckpt == nil || ckpt.GitSHA == "" || ckpt.GitSHA == "unknown" {
		return nil
	}

	currentSHA := "unknown"
	if out, err := runGit("rev-parse", "HEAD"); err == nil {
		currentSHA = string(out)
	}

	if ckpt.GitSHA != currentSHA {
		fmt.Fprintf(os.Stderr, "WARNING: Code changed since checkpoint (was %s, now %s)\n",
			ckpt.GitSHA[:min(8, len(ckpt.GitSHA))], currentSHA[:min(8, len(currentSHA))])
	}
	return nil
}

// cmdCheckpointClear removes the legacy file-based checkpoint.
func cmdCheckpointClear(args []string) error {
	path := ".clavain/checkpoint.json"
	if envPath := os.Getenv("CLAVAIN_CHECKPOINT_FILE"); envPath != "" {
		path = envPath
	}
	_ = os.Remove(path) // ignore errors (file may not exist)
	return nil
}

// cmdCheckpointCompletedSteps outputs the JSON array of completed step names.
func cmdCheckpointCompletedSteps(args []string) error {
	ckpt := lookupCheckpoint(args)
	if ckpt == nil || ckpt.CompletedSteps == nil {
		fmt.Println("[]")
		return nil
	}
	data, _ := json.Marshal(ckpt.CompletedSteps)
	fmt.Println(string(data))
	return nil
}

// cmdCheckpointStepDone exits 0 if the given step was completed, or 1 otherwise.
func cmdCheckpointStepDone(args []string) error {
	if len(args) < 1 {
		return fmt.Errorf("usage: checkpoint-step-done <step_name>")
	}
	ckpt := lookupCheckpoint(args[1:])
	if ckpt == nil || !slices.Contains(ckpt.CompletedSteps, args[0]) {
		os.Exit(1)
	}
	return nil
}
