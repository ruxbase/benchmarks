package main

import (
	"slices"
	"strconv"
	"sync"
	"syscall"
	"time"
)

const maxErrorSamples = 5

// outcomeKind classifies one operation. The kinds are disjoint:
//
//	attempted = completed + timeouts + transport errors
//	completed = valid + http errors + incorrect bodies + unexpected authorization results
type outcomeKind int

const (
	outcomeValid outcomeKind = iota
	outcomeHTTPError
	outcomeUnexpectedAuthz
	outcomeIncorrectBody
	outcomeTimeout
	outcomeTransport
	outcomeExhausted // no record left to mutate: nothing was sent
)

type outcome struct {
	kind    outcomeKind
	status  int
	latency time.Duration
	note    string // sanitized: never a token, password, host or response body
}

// tally collects the outcomes of one worker (not safe for concurrent use).
type tally struct {
	kinds    [outcomeExhausted + 1]int64
	statuses map[int]int64
	latency  histogram
}

func (t *tally) add(o outcome) {
	t.kinds[o.kind]++
	if o.status != 0 {
		if t.statuses == nil {
			t.statuses = map[int]int64{}
		}
		t.statuses[o.status]++
	}
	if o.kind == outcomeValid {
		t.latency.record(o.latency.Microseconds())
	}
}

func (t *tally) merge(other *tally) {
	for i, n := range other.kinds {
		t.kinds[i] += n
	}
	for status, n := range other.statuses {
		if t.statuses == nil {
			t.statuses = map[int]int64{}
		}
		t.statuses[status] += n
	}
	t.latency.merge(&other.latency)
}

func (t *tally) completed() int64 {
	return t.kinds[outcomeValid] + t.kinds[outcomeHTTPError] + t.kinds[outcomeUnexpectedAuthz] + t.kinds[outcomeIncorrectBody]
}

func (t *tally) attempted() int64 {
	return t.completed() + t.kinds[outcomeTimeout] + t.kinds[outcomeTransport]
}

// errorLog keeps a few distinct sanitized messages.
type errorLog struct {
	mu      sync.Mutex
	samples []string
}

func (l *errorLog) add(note string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if note != "" && len(l.samples) < maxErrorSamples && !slices.Contains(l.samples, note) {
		l.samples = append(l.samples, note)
	}
}

func (l *errorLog) list() []string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return append([]string{}, l.samples...)
}

type generatorUsage struct {
	CPUMicros int64 `json:"cpu_us"`
	Workers   int   `json:"workers"`
}

type result struct {
	Schema            int              `json:"schema"`
	TrialID           string           `json:"trial_id"`
	Scenario          string           `json:"scenario"`
	Model             string           `json:"model"`
	Concurrency       int              `json:"concurrency"`
	StartedUnixMS     int64            `json:"started_unix_ms"`
	EndedUnixMS       int64            `json:"ended_unix_ms"`
	ElapsedNS         int64            `json:"elapsed_ns"`
	Attempted         int64            `json:"attempted"`
	Completed         int64            `json:"completed"`
	Successful        int64            `json:"successful"`
	ValidOps          int64            `json:"valid_ops"`
	HTTPErrors        int64            `json:"http_errors"`
	Timeouts          int64            `json:"timeouts"`
	TransportErrors   int64            `json:"transport_errors"`
	SemanticFailures  int64            `json:"semantic_failures"` // acknowledged writes that a read-back after the timed window contradicts
	IncorrectBodies   int64            `json:"incorrect_bodies"`
	UnexpectedAuthz   int64            `json:"unexpected_authz"`
	Dropped           int64            `json:"dropped"` // planned operations that were never sent
	StatusCounts      map[string]int64 `json:"status_counts"`
	Latency           latencySummary   `json:"latency"`
	Histogram         histogramExport  `json:"histogram"`
	Generator         generatorUsage   `json:"generator"`
	CapacityExhausted bool             `json:"capacity_exhausted"`
	ErrorSamples      []string         `json:"error_samples"`
	PostWindowChecks  int              `json:"post_window_checks,omitempty"` // read-backs sent after the timed window
	ThroughputKind    string           `json:"throughput_kind,omitempty"`    // offeredBound, or absent for a closed loop
	Realtime          *realtimeResult  `json:"realtime,omitempty"`
}

// offeredBound marks a throughput that the offered event rate limits: it is not a
// capacity of the server.
const offeredBound = "offered_bound"

// warmupResult reports the untimed warm-up; its operations are never results.
type warmupResult struct {
	Schema          int      `json:"schema"`
	TrialID         string   `json:"trial_id"`
	ElapsedNS       int64    `json:"elapsed_ns"`
	Attempted       int64    `json:"attempted"`
	ValidOps        int64    `json:"valid_ops"`
	HTTPErrors      int64    `json:"http_errors"`
	Timeouts        int64    `json:"timeouts"`
	TransportErrors int64    `json:"transport_errors"`
	IncorrectBodies int64    `json:"incorrect_bodies"`
	UnexpectedAuthz int64    `json:"unexpected_authz"`
	ErrorSamples    []string `json:"error_samples"`
}

func buildWarmup(s spec, total *tally, window timing, samples []string) *warmupResult {
	return &warmupResult{
		Schema: contractSchema, TrialID: s.TrialID, ElapsedNS: window.ended.Sub(window.started).Nanoseconds(),
		Attempted: total.attempted(), ValidOps: total.kinds[outcomeValid], HTTPErrors: total.kinds[outcomeHTTPError],
		Timeouts: total.kinds[outcomeTimeout], TransportErrors: total.kinds[outcomeTransport],
		IncorrectBodies: total.kinds[outcomeIncorrectBody], UnexpectedAuthz: total.kinds[outcomeUnexpectedAuthz],
		ErrorSamples: samples,
	}
}

// timing is the measured window of a trial.
type timing struct {
	started, ended time.Time
	cpuMicros      int64
}

func buildResult(s spec, total *tally, window timing, samples []string) result {
	statuses := make(map[string]int64, len(total.statuses))
	for status, n := range total.statuses {
		statuses[strconv.Itoa(status)] = n
	}
	r := result{
		Schema: contractSchema, TrialID: s.TrialID, Scenario: s.Scenario, Model: s.Model, Concurrency: s.Concurrency,
		StartedUnixMS: window.started.UnixMilli(), EndedUnixMS: window.ended.UnixMilli(),
		ElapsedNS: window.ended.Sub(window.started).Nanoseconds(),
		Attempted: total.attempted(), Completed: total.completed(),
		Successful: total.kinds[outcomeValid], ValidOps: total.kinds[outcomeValid],
		HTTPErrors: total.kinds[outcomeHTTPError], Timeouts: total.kinds[outcomeTimeout],
		TransportErrors: total.kinds[outcomeTransport], IncorrectBodies: total.kinds[outcomeIncorrectBody],
		UnexpectedAuthz: total.kinds[outcomeUnexpectedAuthz], StatusCounts: statuses,
		Latency: total.latency.summary(), Histogram: total.latency.export(),
		Generator:         generatorUsage{CPUMicros: window.cpuMicros, Workers: s.Concurrency},
		CapacityExhausted: total.kinds[outcomeExhausted] > 0, ErrorSamples: samples,
	}
	if s.Model == "count" {
		r.Dropped = s.Requests - r.Attempted
	}
	return r
}

// processCPU returns the user and system CPU time of this process.
func processCPU() int64 {
	var usage syscall.Rusage
	if err := syscall.Getrusage(syscall.RUSAGE_SELF, &usage); err != nil {
		return 0
	}
	return int64(usage.Utime.Sec+usage.Stime.Sec)*1_000_000 + int64(usage.Utime.Usec) + int64(usage.Stime.Usec)
}
