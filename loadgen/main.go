// Command loadgen is the closed-loop workload generator of the single-host
// benchmark. See docs/single-host/EXECUTION.md for its JSON contracts.
//
// All of its output is diagnostic and never ranked evidence.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"os/signal"
	"slices"
	"syscall"
	"time"
)

const (
	exitFailed  = 1
	exitInvalid = 2
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	os.Exit(execute(ctx, os.Args[1:], os.Stdin, os.Stdout, os.Stderr))
}

func execute(ctx context.Context, args []string, stdin io.Reader, stdout, stderr io.Writer) int {
	if len(args) != 1 {
		fmt.Fprintln(stderr, "usage: loadgen list|prepare|check|warmup|run")
		return exitInvalid
	}
	output, code, err := dispatch(ctx, args[0], stdin)
	if err == nil {
		err = json.NewEncoder(stdout).Encode(output)
	}
	if err != nil {
		fmt.Fprintln(stderr, "loadgen "+args[0]+":", err)
		return exitInvalid
	}
	return code
}

func dispatch(ctx context.Context, command string, stdin io.Reader) (any, int, error) {
	if command == "list" {
		return slices.Sorted(maps.Keys(scenarios)), 0, nil
	}
	if !slices.Contains([]string{"prepare", "check", "warmup", "run"}, command) {
		return nil, 0, errors.New("unknown command")
	}
	s, err := readSpec(stdin)
	if err != nil {
		return nil, 0, err
	}
	if command == "warmup" {
		if err := s.validateTrial(); err != nil {
			return nil, 0, err
		}
		r, err := warmup(ctx, s)
		return r, 0, err
	}
	if command == "run" {
		if err := s.validateRun(); err != nil {
			return nil, 0, err
		}
		r, err := run(ctx, s)
		if err == nil && ctx.Err() != nil {
			err = errors.New("interrupted")
		}
		return r, 0, err
	}
	if err := s.validateAdmin(); err != nil {
		return nil, 0, err
	}
	if command == "prepare" {
		report, err := prepare(ctx, s)
		return report, 0, err
	}
	report, err := check(ctx, s)
	if err == nil && report.Status != statusPass {
		return report, exitFailed, nil
	}
	return report, 0, err
}

func millis(ms int64) time.Duration { return time.Duration(ms) * time.Millisecond }
