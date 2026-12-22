package main

import (
	"context"
	"math/rand/v2"
	"sync"
	"sync/atomic"
	"time"
)

type worker struct {
	id  int
	rng *rand.Rand
	tally
}

func newWorker(seed uint64, id int) *worker {
	return &worker{id: id, rng: rand.New(rand.NewPCG(seed, uint64(id)))}
}

// operation sends one request (or one batch) and verifies its response.
type operation func(ctx context.Context, w *worker) outcome

// loadPlan is a closed loop with a fixed concurrency: until the duration ends
// or until the number of requests is sent.
type loadPlan struct {
	concurrency int
	duration    time.Duration
	requests    int64
	seed        uint64
}

// runLoad runs the operation in a bounded worker pool. Operations that are in
// flight when the duration ends are completed and are part of the window.
func runLoad(ctx context.Context, plan loadPlan, errs *errorLog, op operation) (*tally, timing) {
	workers := make([]*worker, plan.concurrency)
	for i := range workers {
		workers[i] = newWorker(plan.seed, i)
	}
	var issued atomic.Int64
	var exhausted atomic.Bool

	window := timing{started: time.Now()}
	cpu := processCPU()
	deadline := window.started.Add(plan.duration)
	more := func() bool {
		if exhausted.Load() || ctx.Err() != nil {
			return false
		}
		if plan.requests > 0 {
			return issued.Add(1) <= plan.requests
		}
		return time.Now().Before(deadline)
	}

	var wg sync.WaitGroup
	for _, w := range workers {
		wg.Go(func() {
			for more() {
				o := op(ctx, w)
				w.add(o)
				errs.add(o.note)
				if o.kind == outcomeExhausted {
					exhausted.Store(true)
				}
			}
		})
	}
	wg.Wait()
	window.ended = time.Now()
	window.cpuMicros = processCPU() - cpu

	total := &tally{}
	for _, w := range workers {
		total.merge(&w.tally)
	}
	return total, window
}
