package main

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	rand2 "math/rand/v2"
	"net/http"
	"net/url"
	"strconv"
	"sync"
	"sync/atomic"
)

const listSize = 20

// env is the state shared by the operations of one process.
type env struct {
	spec    spec
	fx      *fixture
	api     *client
	users   []user
	patches *patchPool
	meta    map[string]string // the sh_meta records written by prepare
	acks    *ackSample
	tag     string // makes the written values unique to this process
	secret  string // password of the accounts created by register
	seq     atomic.Int64
}

func newEnv(s spec) (*env, string, error) {
	users, fingerprint, err := loadUsers(s.UsersFile)
	if err != nil {
		return nil, "", err
	}
	random := make([]byte, 24)
	if _, err := rand.Read(random); err != nil {
		return nil, "", err
	}
	fx := newFixture(s.FixtureSeed, s.PostCount)
	e := &env{
		spec: s, fx: fx, users: users,
		api:     newClient(s.BaseURL, s.timeout(), max(s.Concurrency, orDefault(s.Options.Clients, defaultClients))+loginParallelism),
		patches: newPatchPool(fx, orDefault(s.Options.PatchPasses, defaultPasses)),
		acks:    newAckSample(s.Seed), tag: hex.EncodeToString(random[:5]), secret: hex.EncodeToString(random[5:]),
	}
	e.patches.salt = e.tag
	return e, fingerprint, nil
}

// nextUser rotates through all users, whatever the concurrency is.
func (e *env) nextUser() (sequence, userIndex int) {
	k := int(e.seq.Add(1) - 1)
	return k, k % userCount
}

func pickUser(w *worker) int { return w.rng.IntN(userCount) }

func (e *env) written(kind string, k int) string {
	digest := sha256.Sum256(fmt.Appendf(nil, "%s:%s:%d", e.tag, kind, k))
	return hex.EncodeToString(digest[:])
}

// loadMeta reads the public sh_meta records. They are absent before prepare.
func (e *env) loadMeta(ctx context.Context) error {
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(metaCollection) + "?perPage=200&skipTotal=1"})
	e.meta = map[string]string{}
	if r.err != nil {
		return errors.New("the server is not reachable")
	}
	if r.status == http.StatusNotFound {
		return nil
	}
	page, err := decode[listPage[metaRecord]](r.body)
	if r.status != http.StatusOK || err != nil {
		return fmt.Errorf("cannot read %s (HTTP %d)", metaCollection, r.status)
	}
	for _, record := range page.Items {
		e.meta[record.Key] = record.Value
	}
	return nil
}

// rows returns how many records prepare created in the collection.
func (e *env) rows(collection string) int {
	n, _ := strconv.Atoi(e.meta["rows:"+collection])
	return n
}

// requirePrepared fails when prepare did not complete for the collections.
func (e *env) requirePrepared(collections []string) error {
	if len(collections) > 0 && e.meta["fixture"] != e.fixtureKey() {
		return errors.New("prepare has not run for this fixture")
	}
	for _, name := range collections {
		if _, ok := e.meta["rows:"+name]; !ok {
			return fmt.Errorf("prepare has not created %s", name)
		}
	}
	return nil
}

func (e *env) fixtureKey() string {
	return fmt.Sprintf("%d:%d", e.fx.seed, e.fx.posts)
}

func recordsPath(collection string) string { return "/api/collections/" + collection + "/records" }

func query(pairs ...string) url.Values {
	q := url.Values{}
	for i := 0; i < len(pairs); i += 2 {
		q.Set(pairs[i], pairs[i+1])
	}
	return q
}

type listPage[T any] struct {
	TotalItems int `json:"totalItems"`
	Items      []T `json:"items"`
}

const maxAckChecks = 100

// ackSample keeps a uniform sample of read-back checks of acknowledged writes.
// They run after the timed window.
type ackSample struct {
	mu     sync.Mutex
	rng    *rand2.Rand
	seen   int
	checks []func(ctx context.Context) error
}

func newAckSample(seed uint64) *ackSample {
	return &ackSample{rng: rand2.New(rand2.NewPCG(seed, 1<<32))}
}

func (a *ackSample) add(check func(ctx context.Context) error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.seen++
	if len(a.checks) < maxAckChecks {
		a.checks = append(a.checks, check)
	} else if i := a.rng.IntN(a.seen); i < maxAckChecks {
		a.checks[i] = check
	}
}

func (a *ackSample) verify(ctx context.Context, errs *errorLog) (failures int64) {
	for _, check := range a.checks {
		if err := check(ctx); err != nil {
			failures++
			errs.add("read-back after the timed window: " + err.Error())
		}
	}
	return failures
}
