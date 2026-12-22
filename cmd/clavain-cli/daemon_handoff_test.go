//go:build !windows

package main

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// A separate process lets the test interrupt a real --once run, or start a
// competing daemon, without changing the test runner's signal handlers or cwd.
func TestDaemonHelper(t *testing.T) {
	if os.Getenv("DAEMON_TEST_HELPER") != "1" {
		return
	}
	workerDispatchStartTimeout = 500 * time.Millisecond
	args := []string{"--once", "--worker-thread-cmd", "./allocator"}
	if os.Getenv("USE_DEFAULT") == "" {
		args = append(args, "--worker-dispatch-cmd", "./worker")
	}
	os.Args = append([]string{os.Args[0], "daemon"}, args...)
	main()
}

const writeAck = "echo \"$CLAVAIN_WORKER_THREAD_ID\" > \"$CLAVAIN_WORKER_ACK_FILE\"\n"

type daemonRun struct {
	*exec.Cmd
	output bytes.Buffer
}

func startDaemonTest(t *testing.T, project string, env ...string) *daemonRun {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	r := &daemonRun{Cmd: exec.CommandContext(ctx, os.Args[0], "-test.run=^TestDaemonHelper$")}
	r.Dir = project
	r.Env = append(os.Environ(), "DAEMON_TEST_HELPER=1", "GORACE=atexit_sleep_ms=0")
	r.Env = append(r.Env, env...)
	r.Stdout, r.Stderr = &r.output, &r.output
	if err := r.Start(); err != nil {
		cancel()
		t.Fatal(err)
	}
	t.Cleanup(func() {
		cancel()
		if r.ProcessState == nil {
			_ = r.Wait()
		}
	})
	return r
}

func (r *daemonRun) wantFailure(t *testing.T, want string) {
	t.Helper()
	err := r.Wait()
	if err == nil || r.ProcessState.ExitCode() < 0 || !strings.Contains(r.output.String(), want) {
		t.Errorf("expected failure containing %q, got %v\n%s", want, err, r.output.String())
	}
}

func awaitDaemonFile(t *testing.T, path string) string {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		if b, err := os.ReadFile(path); err == nil && len(b) > 0 {
			return strings.TrimSpace(string(b))
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatalf("timed out awaiting %s", path)
	return ""
}

func handoffFixture(t *testing.T, worker string) (project, pending, events string) {
	t.Helper()
	project, logDir, events := setupDaemonPolicyFixture(t)
	t.Setenv("TRACKER", filepath.Join(project, ".beads"))
	t.Setenv("EVENTS", events)
	writeExecutableScript(t, project, "allocator", "#!/bin/sh\necho thr_worker0001\n")
	writeExecutableScript(t, project, "worker", "#!/bin/sh\n"+worker+"\n")
	bin := t.TempDir()
	writeExecutableScript(t, bin, "bd", `#!/bin/sh
echo "$*" >> "$EVENTS"
if [ "$1" = set-state ] && [ -s child ] && kill -0 "$(cat child)" 2>/dev/null; then echo early >> "$EVENTS"; fi
case "$1" in
 where) printf '{"path":"%s"}\n' "$TRACKER";;
 ready) printf '[{"id":"%s","priority":2}]\n' "${BEAD:-iv-d1}";;
 list)
   if [ "$BLOCK" = list ]; then kill -TERM "$PPID"; sleep .1; fi
   echo '[]';;
 show)
   if [ "$OWNER" = unreadable ]; then exit 1; fi
   printf '[{"id":"iv-d1","status":"%s","assignee":"%s","metadata":{"thread_id":"thr_worker0001"}}]\n' "${STATUS:-in_progress}" "${OWNER-thr_worker0001}";;
 --actor)
   case "$5" in
    --claim)
      case "$BLOCK" in
       claim) kill -TERM "$PPID"; sleep .1;;
       lost) echo committed > claimed; exit 1;;
       crash) echo committed > claimed; kill -KILL "$PPID";;
       loser) exit 1;;
      esac;;
    --status=open) if [ "$BLOCK" = claim ]; then echo denied >&2; exit 1; fi;;
    claimed_by=released)
      if [ -s child ] && kill -0 "$(cat child)" 2>/dev/null; then echo early >> "$EVENTS"; fi;;
   esac;;
esac
exit 0
`)
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	return project, pendingClaimPath(logDir, "iv-d1"), events
}

const manualRelease = "bd --actor thr_worker0001 update iv-d1 --status=open --assignee="

func TestDaemonFillsSlotInSamePoll(t *testing.T) {
	for _, tc := range []struct{ name, prefix, allocations string }{
		{"already assigned", `{"id":"busy-1","assignee":"other"},{"id":"busy-2","assignee":"other"},`, "free\n"},
		{"lost race", `{"id":"raced"},`, "raced\nfree\n"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			project, _, _ := setupDaemonPolicyFixture(t)
			bin := t.TempDir()
			t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
			writeExecutableScript(t, bin, "bd", `#!/bin/sh
case "$1" in
 where) printf '{"path":"%s/.beads"}\n' "$PWD";;
 ready) echo poll >> polls; echo '[`+tc.prefix+`{"id":"free"},{"id":"later"}]';;
 list) echo '[]';;
 --actor) if [ "$5" = --claim ] && [ "$4" != free ]; then exit 1; fi;;
 show)
   owner=other
   if [ "$2" = free ]; then owner=worker-free; fi
   printf '{"id":"%s","status":"in_progress","assignee":"%s"}\n' "$2" "$owner";;
esac
`)
			allocator := writeExecutableScript(t, bin, "alloc", `#!/bin/sh
echo "$CLAVAIN_BEAD_ID" >> allocations
echo "worker-$CLAVAIN_BEAD_ID"
`)
			worker := writeExecutableScript(t, bin, "run", "#!/bin/sh\n"+writeAck+"echo \"$CLAVAIN_BEAD_ID\" >> dispatches\n")
			if err := cmdDaemon([]string{"--once", "--max-concurrent=1", "--project-dir", project,
				"--worker-thread-cmd", allocator, "--worker-dispatch-cmd", worker}); err != nil {
				t.Fatal(err)
			}
			for file, want := range map[string]string{"polls": "poll\n", "allocations": tc.allocations, "dispatches": "free\n"} {
				if got, err := os.ReadFile(filepath.Join(project, file)); err != nil || string(got) != want {
					t.Errorf("%s = %q, want %q (err %v)", file, got, want, err)
				}
			}
		})
	}
}

func TestDaemonLostClaimRace(t *testing.T) {
	project, pending, events := handoffFixture(t, "echo unexpected >> \"$EVENTS\"")
	for attempt := 1; attempt <= 2; attempt++ {
		r := startDaemonTest(t, project, "BLOCK=loser", "OWNER=someone-else")
		if err := r.Wait(); err != nil {
			t.Errorf("attempt %d: %v\n%s", attempt, err, r.output.String())
		}
		if _, err := os.Stat(pending); !os.IsNotExist(err) {
			t.Errorf("lost race left a record: %v", err)
		}
	}
	b, _ := os.ReadFile(events)
	if strings.Count(string(b), "--claim\nshow iv-d1 --json") != 2 ||
		strings.Contains(string(b), "unexpected") || strings.Contains(string(b), "--status=open") {
		t.Fatalf("expected only fresh ownership checks after losing claims:\n%s", b)
	}
}

func TestDaemonAmbiguousClaim(t *testing.T) {
	for _, owner := range []string{"", "thr_worker0001", "unreadable"} {
		t.Run("owner="+owner, func(t *testing.T) {
			project, pending, events := handoffFixture(t, "exit 0")
			startDaemonTest(t, project, "BLOCK=lost", "OWNER="+owner).wantFailure(t, manualRelease)
			checkRetained(t, pending, events)
			if b, _ := os.ReadFile(events); !strings.Contains(string(b), "--claim\nshow iv-d1 --json") {
				t.Fatalf("missing post-failure ownership check:\n%s", b)
			}
		})
	}
}

func checkRetained(t *testing.T, pending, events string) {
	t.Helper()
	if _, err := os.Stat(pending); err != nil {
		t.Error(err)
	}
	b, _ := os.ReadFile(events)
	if strings.Contains(string(b), "--status=open") || strings.Contains(string(b), "claimed_by=released") {
		t.Errorf("unexpected release:\n%s", b)
	}
}

func TestDaemonHandoff(t *testing.T) {
	for _, tc := range []struct{ name, worker, env string }{
		{"ack-fast", writeAck + "exit 7", ""},
		{"ack-delayed", writeAck + "sleep .12; exit 7", ""},
		{"new-assignee", "exit 7", "OWNER=another"},
		{"closed", "exit 7", "STATUS=closed"},
		{"lost-response", "exit 0", "BLOCK=lost"},
		{"default-preflight", "", "USE_DEFAULT=1"},
		{"ack-timeout", "sleep 3", ""},
		{"rollback-refused", "exit 0", "BLOCK=claim"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			project, pending, events := handoffFixture(t, tc.worker)
			writeExecutableScript(t, filepath.Join(os.Getenv("CLAVAIN_DIR"), "scripts"), "dispatch.sh", "#!/bin/sh\necho 'ic unavailable' >&2\nexit 1\n")
			startDaemonTest(t, project, tc.env).wantFailure(t, manualRelease)
			if tc.name == "rollback-refused" {
				if b, _ := os.ReadFile(events); !strings.Contains(string(b), "--status=open") {
					t.Errorf("release not attempted: %s", b)
				}
			} else {
				checkRetained(t, pending, events)
			}
		})
	}
	t.Run("signal-during-list", func(t *testing.T) {
		project, _, events := handoffFixture(t, "exit 0")
		r := startDaemonTest(t, project, "BLOCK=list")
		_ = r.Wait()
		b, _ := os.ReadFile(events)
		if !strings.Contains(string(b), "list ") || strings.Contains(string(b), "--claim") {
			t.Errorf("expected stop at list:\n%s", b)
		}
	})
	t.Run("unicode-space", func(t *testing.T) {
		project, _, events := handoffFixture(t, "exit 0")
		writeExecutableScript(t, project, "allocator", "#!/bin/sh\necho 'thr_worker0001\u00a0'\n")
		startDaemonTest(t, project).wantFailure(t, "single token")
		if b, _ := os.ReadFile(events); strings.Contains(string(b), "--claim") {
			t.Errorf("invalid claim: %s", b)
		}
	})
}

func TestDaemonRestartReport(t *testing.T) {
	for _, mode := range []string{"crash", "ack", "stale-metadata", "reused-pid", "other-project"} {
		t.Run(mode, func(t *testing.T) {
			project, pending, events := handoffFixture(t, "kill -STOP \"$PPID\"\n"+writeAck+"echo $$ > alive\nexec sleep 10")
			switch mode {
			case "crash":
				r := startDaemonTest(t, project, "BLOCK=crash")
				_ = r.Wait()
				awaitDaemonFile(t, filepath.Join(project, "claimed"))
			case "ack":
				r := startDaemonTest(t, project)
				// Stop the daemon while the hook writes its ack, before it can consume it.
				pid, err := strconv.Atoi(awaitDaemonFile(t, filepath.Join(project, "alive")))
				if err != nil || pid <= 0 {
					t.Fatal("invalid worker pid")
				}
				defer syscall.Kill(pid, syscall.SIGKILL)
				_ = r.Process.Kill()
				_ = r.Wait()
				if syscall.Kill(pid, 0) != nil {
					t.Fatal("worker already dead")
				}
			default:
				pid := 0
				if mode == "reused-pid" {
					pid = os.Getpid()
				} else {
					t.Setenv("OWNER", "another")
				}
				if err := os.WriteFile(pending, []byte(fmt.Sprintf(`{"bead_id":"iv-d1","worker_thread_id":"thr_worker0001","daemon_pid":%d}`, pid)), 0600); err != nil {
					t.Fatal(err)
				}
			}
			if mode == "other-project" {
				project = secondDaemonProject(t)
			}
			writeExecutableScript(t, project, "worker", "#!/bin/sh\nexit 7\n")
			before, _ := os.ReadFile(events)
			startDaemonTest(t, project).wantFailure(t, manualRelease)
			after, _ := os.ReadFile(events)
			if strings.Contains(strings.TrimPrefix(string(after), string(before)), "ready ") {
				t.Errorf("startup polled despite pending record: %s", after)
			}
			checkRetained(t, pending, events)
		})
	}
}

func secondDaemonProject(t *testing.T) string {
	t.Helper()
	project := t.TempDir()
	if err := os.Symlink(os.Getenv("TRACKER"), filepath.Join(project, ".beads")); err != nil {
		t.Fatal(err)
	}
	writeExecutableScript(t, project, "allocator", "#!/bin/sh\necho thr_worker0001\n")
	writeExecutableScript(t, project, "worker", "#!/bin/sh\n"+writeAck)
	return project
}

func TestDaemonCompetingClaims(t *testing.T) {
	for _, mode := range []string{"another-bead", "loser"} {
		t.Run(mode, func(t *testing.T) {
			project, pending, events := handoffFixture(t, `echo ready > started
while [ ! -e proceed ]; do sleep .01; done
`+writeAck)
			first := startDaemonTest(t, project)
			awaitDaemonFile(t, filepath.Join(project, "started"))
			second, bead := project, "iv-d1"
			if mode == "another-bead" {
				second, bead = secondDaemonProject(t), "iv-d2"
			}
			startDaemonTest(t, second, "BLOCK="+mode, "BEAD="+bead).wantFailure(t, "lock")
			checkRetained(t, pending, events)
			if err := os.WriteFile(filepath.Join(project, "proceed"), nil, 0600); err != nil {
				t.Fatal(err)
			}
			if err := first.Wait(); err != nil {
				t.Errorf("first: %v %s", err, first.output.String())
			}
			if b, _ := os.ReadFile(events); strings.Count(string(b), "--claim") != 1 {
				t.Errorf("competing claims: %s", b)
			}
		})
	}
}

func TestDaemonDescendants(t *testing.T) {
	for _, mode := range []string{"exit", "signal"} {
		t.Run(mode, func(t *testing.T) {
			worker := `sh -c 'trap "" TERM; echo $$ > child; exec sleep 4' &
while [ ! -s child ]; do sleep .01; done
` + writeAck + "echo ready > started\n"
			if mode == "signal" {
				worker += "wait\n"
			}
			project, _, events := handoffFixture(t, worker)
			r := startDaemonTest(t, project)
			awaitDaemonFile(t, filepath.Join(project, "started"))
			pid, err := strconv.Atoi(awaitDaemonFile(t, filepath.Join(project, "child")))
			if err != nil || pid <= 0 {
				t.Fatal("invalid child PID")
			}
			if mode == "signal" {
				time.Sleep(80 * time.Millisecond)
				if err := r.Process.Signal(syscall.SIGTERM); err != nil {
					t.Fatal(err)
				}
			}
			before := time.Now()
			err = r.Wait()
			if mode == "signal" && (time.Since(before) > time.Second || err == nil) {
				t.Errorf("shutdown: %v %s", err, r.output.String())
			}
			if syscall.Kill(pid, 0) == nil {
				_ = syscall.Kill(pid, syscall.SIGKILL)
				t.Error("child still alive")
			}
			if b, _ := os.ReadFile(events); strings.Contains(string(b), "early") {
				t.Errorf("released with live child: %s", b)
			}
		})
	}
}

// Start a separate session without relying on a platform-specific setsid CLI.
func TestDaemonSessionChild(t *testing.T) {
	if os.Getenv("DAEMON_TEST_HELPER") != "1" {
		return
	}
	if _, err := syscall.Setsid(); err != nil {
		t.Fatal(err)
	}
	t.Fatal(syscall.Exec("/bin/sh", []string{"sh", "-c", "echo $$ > session-child; exec sleep 10"}, os.Environ()))
}

func TestDaemonShutdownAllowsHookCleanup(t *testing.T) {
	project, pending, events := handoffFixture(t, `
"$TEST_BINARY" -test.run='^TestDaemonSessionChild$' &
child=$!
trap 'kill "$child"; wait "$child"; echo done > cleaned; exit 0' TERM
`+writeAck+"wait")
	r := startDaemonTest(t, project, "TEST_BINARY="+os.Args[0])
	pid, err := strconv.Atoi(awaitDaemonFile(t, filepath.Join(project, "session-child")))
	if err != nil || pid <= 0 {
		t.Fatal("invalid session child PID")
	}
	if err := r.Process.Signal(syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	r.wantFailure(t, manualRelease)
	if syscall.Kill(pid, 0) == nil {
		_ = syscall.Kill(pid, syscall.SIGKILL)
		t.Error("separate-session child survived shutdown")
	}
	if _, err := os.Stat(filepath.Join(project, "cleaned")); err != nil {
		t.Error("worker TERM handler did not finish")
	}
	checkRetained(t, pending, events)
}
