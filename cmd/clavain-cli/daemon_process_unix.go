//go:build !windows

package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"
)

var daemonPlatformError error

func lockDaemonTracker() (*os.File, error) {
	// bd where follows redirects and workspace overrides across project roots.
	out, err := runBDCapture("where", "--json")
	if err != nil {
		return nil, err
	}
	var where struct {
		Path string `json:"path"`
	}
	if json.Unmarshal(out, &where) != nil || !filepath.IsAbs(where.Path) {
		return nil, errors.New("bd where --json returned no absolute tracker path")
	}
	// Lock the directory inode itself so there is no stale lockfile to remove.
	path, err := filepath.EvalSymlinks(where.Path)
	if err != nil {
		return nil, err
	}
	dir, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(dir.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		dir.Close()
		return nil, fmt.Errorf("exclusive daemon lock on %s (only one live daemon per tracker): %w", where.Path, err)
	}
	return dir, nil
}

// Observe the leader without reaping it. Only finishGroup calls Wait, so
// the kernel cannot reuse this process group ID before the final signal.
func startDaemonGroup(cmd *exec.Cmd) (<-chan error, error) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	exited := make(chan error, 1)
	go func() { exited <- waitDaemonLeader(cmd.Process.Pid) }()
	return exited, nil
}

// Hooks must stay in the foreground and keep descendants in their group.
// Kill stragglers even on normal leader exit. After Wait only probe for
// disappearance. If we cannot confirm it, retain the claim and markers.
func finishGroup(cmd *exec.Cmd, exited <-chan error) error {
	pgid := cmd.Process.Pid
	// A nil channel means the caller already observed a normal leader
	// exit. Otherwise allow the supervisor to stop separate sessions.
	if exited != nil {
		_ = syscall.Kill(-pgid, syscall.SIGTERM)
		select {
		case err := <-exited:
			if err == nil {
				exited = nil
			}
		case <-time.After(2 * time.Second):
		}
	}
	killErr := syscall.Kill(-pgid, syscall.SIGKILL)
	// Darwin can return EPERM for a group containing only the unreaped
	// leader. Require a known exit and still confirm ESRCH after Wait.
	if errors.Is(killErr, syscall.ESRCH) || (exited == nil && errors.Is(killErr, syscall.EPERM)) {
		killErr = nil
	}
	err := cmd.Wait()
	// The caller interprets the leader exit status.
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		err = nil
	}
	deadline := time.Now().Add(time.Second)
	for !errors.Is(syscall.Kill(-pgid, 0), syscall.ESRCH) {
		if time.Now().After(deadline) {
			return fmt.Errorf("cannot confirm exit of process group %d", pgid)
		}
		time.Sleep(5 * time.Millisecond)
	}
	return errors.Join(killErr, err)
}
