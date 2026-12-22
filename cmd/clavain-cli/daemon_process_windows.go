package main

import (
	"errors"
	"os"
	"os/exec"
)

var daemonPlatformError = errors.New("daemon: live worker dispatch is unsupported on Windows, use --dry-run")

func lockDaemonTracker() (*os.File, error)             { return nil, daemonPlatformError }
func startDaemonGroup(*exec.Cmd) (<-chan error, error) { return nil, daemonPlatformError }
func finishGroup(*exec.Cmd, <-chan error) error        { return daemonPlatformError }
