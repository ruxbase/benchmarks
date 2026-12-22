package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"slices"
)

const (
	statusPass         = "PASS"
	statusFail         = "FAIL"
	statusUnsupported  = "UNSUPPORTED"
	semanticProbeCount = 5
)

type checkResult struct {
	Status string `json:"status"`
	Detail string `json:"detail"`
}

type checkReport struct {
	Status string                 `json:"status"`
	Checks map[string]checkResult `json:"checks"` // by scenario name
}

// errUnsupported marks a scenario that the server cannot run as configured.
var errUnsupported = errors.New("unsupported")

// probe verifies that allowed requests succeed and forbidden ones are refused
// without effect. It leaves the canonical data unchanged.
type probe func(ctx context.Context, c *checker) error

func both(first, second probe) probe {
	return func(ctx context.Context, c *checker) error {
		if err := first(ctx, c); err != nil {
			return err
		}
		return second(ctx, c)
	}
}

type checker struct {
	e                *env
	admin            admin
	canonical        *canonicalResult // shared by the scenarios on canonical posts
	allowed, refused int
}

type canonicalResult struct {
	err              error
	allowed, refused int
}

// check probes the scenarios one by one. It is never timed.
func check(ctx context.Context, s spec) (*checkReport, error) {
	e, fingerprint, err := newEnv(s)
	if err != nil {
		return nil, err
	}
	a, _, err := newAdmin(ctx, e)
	if err != nil {
		return nil, err
	}
	if err := e.loadMeta(ctx); err != nil {
		return nil, err
	}
	if e.meta["fixture"] != "" { // sh_meta exists only after prepare
		if _, err := a.recordStrictRLS(ctx, e); err != nil {
			return nil, err
		}
	}
	if err := e.api.signIn(ctx, usersCollection, e.users, tokenCachePath(fingerprint)); err != nil {
		return nil, err
	}
	c := &checker{e: e, admin: a}
	report := &checkReport{Status: statusPass, Checks: map[string]checkResult{}}
	for _, name := range s.Options.Scenarios {
		outcome := c.scenario(ctx, scenarios[name])
		if outcome.Status == statusFail {
			report.Status = statusFail
		}
		report.Checks[name] = outcome
	}
	return report, nil
}

func (c *checker) scenario(ctx context.Context, def scenarioDef) checkResult {
	c.allowed, c.refused = 0, 0
	err := c.e.requirePrepared(def.collections)
	if err == nil {
		err = def.probe(ctx, c)
	}
	semantic := 0
	if err == nil && !def.mutating {
		op, w := def.op(c.e), newWorker(c.e.spec.Seed, 0)
		for ; semantic < semanticProbeCount && err == nil; semantic++ {
			if o := op(ctx, w); o.kind != outcomeValid {
				err = errors.New(o.note)
			}
		}
	}
	switch {
	case errors.Is(err, errUnsupported):
		return checkResult{statusUnsupported, err.Error()}
	case err != nil:
		return checkResult{statusFail, err.Error()}
	}
	return checkResult{statusPass, fmt.Sprintf("%d allowed, %d refused and %d semantic probes", c.allowed, c.refused, semantic)}
}

// allow requires the status and returns the body.
func (c *checker) allow(what string, r reply, status int) ([]byte, error) {
	if r.err != nil || r.status != status {
		return nil, fmt.Errorf("%s: HTTP %d instead of %d", what, r.status, status)
	}
	c.allowed++
	return r.body, nil
}

// allowJSON requires HTTP 200 and the expected value.
func allowJSON[T any](c *checker, what string, r reply, valid func(T) bool) error {
	body, err := c.allow(what, r, http.StatusOK)
	if err != nil {
		return err
	}
	if value, err := decode[T](body); err != nil || !valid(value) {
		return fmt.Errorf("%s: %w", what, errMismatch)
	}
	return nil
}

// refuse requires an authorization denial. A refused create is a HTTP 400 in the
// PocketBase API, so the caller must also verify that nothing was written.
func (c *checker) refuse(what string, r reply) error {
	if r.err != nil || !slices.Contains([]int{400, 401, 403, 404}, r.status) {
		return fmt.Errorf("%s: was not refused (HTTP %d)", what, r.status)
	}
	c.refused++
	return nil
}

func (c *checker) refuseAll(replies map[string]reply) error {
	for what, r := range replies {
		if err := c.refuse(what, r); err != nil {
			return err
		}
	}
	return nil
}

// refuseList requires an empty list: a rule filters lists instead of refusing them.
func (c *checker) refuseList(what string, r reply) error {
	if r.err != nil || r.status != http.StatusOK {
		return c.refuse(what, r)
	}
	page, err := decode[listPage[item]](r.body)
	if err != nil || len(page.Items) != 0 || page.TotalItems != 0 {
		return fmt.Errorf("%s: records are visible", what)
	}
	c.refused++
	return nil
}

func (c *checker) anonymous(ctx context.Context, method, path string, body any) reply {
	return c.e.api.do(ctx, request{method: method, path: path, body: body})
}

// notStored requires that no record of the collection has the title.
func (c *checker) notStored(ctx context.Context, collection, title string) error {
	q := query("perPage", "1", "fields", "id", "filter", fmt.Sprintf("title = %q", title))
	r := c.admin.do(ctx, http.MethodGet, recordsPath(collection)+"?"+q.Encode(), nil)
	page, err := decode[listPage[item]](r.body)
	if r.err != nil || r.status != http.StatusOK || err != nil || page.TotalItems != 0 {
		return fmt.Errorf("a refused write to %s was stored", collection)
	}
	return nil
}
