package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"strconv"
	"sync"
	"time"
)

const (
	metaStrictRLS       = "rls_strict"
	seedParallelism     = 4
	maxSeedBatch        = 50
	maintenanceDeadline = 60 * time.Second
)

// admin sends the superuser requests of prepare and check.
type admin struct {
	api   *client
	token string
}

func (a admin) do(ctx context.Context, method, path string, body any) reply {
	return a.api.do(ctx, request{method: method, path: path, token: a.token, body: body})
}

func (a admin) ok(ctx context.Context, what, method, path string, body any) (reply, error) {
	r := a.do(ctx, method, path, body)
	if r.err != nil || (r.status != http.StatusOK && r.status != http.StatusNoContent) {
		return r, fmt.Errorf("%s failed (HTTP %d)", what, r.status)
	}
	return r, nil
}

type serverSettings struct {
	Batch struct {
		Enabled     bool `json:"enabled"`
		MaxRequests int  `json:"maxRequests"`
	} `json:"batch"`
	RateLimits struct {
		Enabled bool `json:"enabled"`
	} `json:"rateLimits"`
}

// newAdmin signs in and checks the settings that the scenarios rely on. It never
// changes them.
func newAdmin(ctx context.Context, e *env) (admin, serverSettings, error) {
	var settings serverSettings
	api := newClient(e.spec.BaseURL, maintenanceDeadline, loginParallelism)
	token, err := api.adminLogin(ctx, e.spec.Options.AdminEmail, e.spec.Options.AdminPassword)
	if err != nil {
		return admin{}, settings, err
	}
	a := admin{api: api, token: token}
	r, err := a.ok(ctx, "reading the settings", http.MethodGet, "/api/settings", nil)
	if err != nil {
		return a, settings, err
	}
	if settings, err = decode[serverSettings](r.body); err != nil {
		return a, settings, err
	}
	if !settings.Batch.Enabled || settings.Batch.MaxRequests < 1 {
		return a, settings, errors.New("the batch API must be enabled in the server settings")
	}
	if settings.RateLimits.Enabled {
		return a, settings, errors.New("the server rate limits must be disabled for the benchmark")
	}
	return a, settings, nil
}

type prepareReport struct {
	Status      string         `json:"status"`
	Collections map[string]int `json:"collections"` // records created by this call
	Reused      []string       `json:"reused"`
	StrictRLS   bool           `json:"rls_strict"`
	Seconds     float64        `json:"seconds"`
}

// prepare creates the sh_* collections that the scenarios need. A collection is
// recorded in sh_meta after its last record, so a repeated call skips it and an
// interrupted call is detected.
func prepare(ctx context.Context, s spec) (*prepareReport, error) {
	start := time.Now()
	e, _, err := newEnv(s)
	if err != nil {
		return nil, err
	}
	a, settings, err := newAdmin(ctx, e)
	if err != nil {
		return nil, err
	}
	ids, err := a.collectionIDs(ctx)
	if err != nil {
		return nil, err
	}
	if err := a.openMeta(ctx, e, ids); err != nil {
		return nil, err
	}
	report := &prepareReport{Status: "PASS", Collections: map[string]int{}, Reused: []string{}}
	if report.StrictRLS, err = a.recordStrictRLS(ctx, e); err != nil {
		return nil, err
	}
	for _, def := range neededCollections(s.Options.Scenarios) {
		if _, done := e.meta["rows:"+def.name]; done {
			report.Reused = append(report.Reused, def.name)
			continue
		}
		if ids[def.name] != "" {
			return nil, fmt.Errorf("%s exists but its preparation did not complete: use a fresh database", def.name)
		}
		rows, err := a.createCollection(ctx, e, def, ids, min(settings.Batch.MaxRequests, maxSeedBatch))
		if err != nil {
			return nil, err
		}
		report.Collections[def.name] = rows
	}
	report.Seconds = time.Since(start).Seconds()
	return report, nil
}

func neededCollections(names []string) []collectionDef {
	var defs []collectionDef
	for _, def := range collectionDefs() {
		if slices.ContainsFunc(names, func(name string) bool { return slices.Contains(scenarios[name].collections, def.name) }) {
			defs = append(defs, def)
		}
	}
	return defs
}

func (a admin) collectionIDs(ctx context.Context) (map[string]string, error) {
	r, err := a.ok(ctx, "listing the collections", http.MethodGet, "/api/collections?perPage=500&skipTotal=1", nil)
	if err != nil {
		return nil, err
	}
	page, err := decode[listPage[struct{ ID, Name string }]](r.body)
	if err != nil {
		return nil, err
	}
	ids := map[string]string{}
	for _, c := range page.Items {
		ids[c.Name] = c.ID
	}
	for _, name := range []string{"bench_tenants", "bench_users", "bench_categories", postsCollection, commentsCollection} {
		if ids[name] == "" {
			return nil, fmt.Errorf("the canonical collection %s is missing: seed the database first", name)
		}
	}
	return ids, nil
}

func (a admin) openMeta(ctx context.Context, e *env, ids map[string]string) error {
	if ids[metaCollection] == "" {
		def := collectionDef{name: metaCollection, fields: []map[string]any{text("key"), text("value")}, list: rule(""), view: rule(""),
			indexes: []string{"CREATE UNIQUE INDEX idx_sh_meta_key ON sh_meta (key)"}}
		create := def.definition(ids)
		if _, err := a.ok(ctx, "creating "+metaCollection, create.method, create.path, create.body); err != nil {
			return err
		}
	}
	if err := e.loadMeta(ctx); err != nil {
		return err
	}
	switch e.meta["fixture"] {
	case e.fixtureKey():
		return nil
	case "":
		return a.setMeta(ctx, e, "fixture", e.fixtureKey())
	default:
		return errors.New("the database was prepared for another fixture")
	}
}

func (a admin) setMeta(ctx context.Context, e *env, key, value string) error {
	id := e.fx.item("m:"+key, 0).Title[5:20] // a stable id for the key
	if e.meta[key] == value {
		return nil
	}
	body := map[string]any{"id": id, "key": key, "value": value}
	_, err := a.ok(ctx, "recording "+key, http.MethodPost, "/api/batch", map[string]any{"requests": []any{
		map[string]any{"method": http.MethodPut, "url": recordsPath(metaCollection), "body": body}}})
	if err == nil {
		e.meta[key] = value
	}
	return err
}

type rlsState struct {
	Strict      bool   `json:"strict"`
	ApplyStatus string `json:"applyStatus"`
}

func (a admin) rlsState(ctx context.Context, collection string) (rlsState, error) {
	r, err := a.ok(ctx, "reading the RLS state", http.MethodGet, "/api/collections/"+collection+"/rls", nil)
	if err != nil {
		return rlsState{}, err
	}
	return decode[rlsState](r.body)
}

// recordStrictRLS stores the current mode, which run cannot read without a superuser.
func (a admin) recordStrictRLS(ctx context.Context, e *env) (bool, error) {
	state, err := a.rlsState(ctx, postsCollection)
	if err != nil {
		return false, err
	}
	return state.Strict, a.setMeta(ctx, e, metaStrictRLS, strconv.FormatBool(state.Strict))
}

func (a admin) createCollection(ctx context.Context, e *env, def collectionDef, ids map[string]string, batch int) (int, error) {
	create := def.definition(ids)
	r, err := a.ok(ctx, "creating "+def.name, create.method, create.path, create.body)
	if err != nil {
		return 0, err
	}
	created, err := decode[struct{ ID, Name string }](r.body)
	if err != nil || created.Name != def.name || created.ID == "" {
		return 0, fmt.Errorf("creating %s returned another collection", def.name)
	}
	ids[def.name] = created.ID
	rows := 0
	if def.rows != nil {
		rows = def.rows(e)
		if err := a.seedRows(ctx, e, def, rows, batch); err != nil {
			return 0, err
		}
		if err := a.verifyCount(ctx, def.name, rows); err != nil {
			return 0, err
		}
	}
	return rows, a.setMeta(ctx, e, "rows:"+def.name, strconv.Itoa(rows))
}

func (a admin) verifyCount(ctx context.Context, collection string, rows int) error {
	r, err := a.ok(ctx, "counting "+collection, http.MethodGet, recordsPath(collection)+"?perPage=1&fields=id", nil)
	if err != nil {
		return err
	}
	if page, err := decode[listPage[item]](r.body); err != nil || page.TotalItems != rows {
		return fmt.Errorf("%s does not have the expected number of records", collection)
	}
	return nil
}

// seedRows writes the rows through the batch API with a few parallel requests.
func (a admin) seedRows(ctx context.Context, e *env, def collectionDef, rows, batch int) error {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	starts := make(chan int)
	var wg sync.WaitGroup
	for range seedParallelism {
		wg.Go(func() {
			for from := range starts {
				if err := a.seedBatch(ctx, e, def, from, min(from+batch, rows)); err != nil {
					cancel(err)
				}
			}
		})
	}
	for from := 0; from < rows && ctx.Err() == nil; from += batch {
		starts <- from
	}
	close(starts)
	wg.Wait()
	return context.Cause(ctx)
}

func (a admin) seedBatch(ctx context.Context, e *env, def collectionDef, from, to int) error {
	requests := make([]any, 0, to-from)
	for k := from; k < to; k++ {
		requests = append(requests, map[string]any{"method": http.MethodPost, "url": recordsPath(def.name), "body": def.row(e, k)})
	}
	r, err := a.ok(ctx, "seeding "+def.name, http.MethodPost, "/api/batch", map[string]any{"requests": requests})
	if err != nil {
		return err
	}
	results, err := decode[[]struct {
		Status int  `json:"status"`
		Body   item `json:"body"`
	}](r.body)
	if err != nil || len(results) != len(requests) {
		return fmt.Errorf("seeding %s returned an unexpected result", def.name)
	}
	for i, result := range results {
		if result.Status != http.StatusOK || result.Body.ID != recordID(itemPrefix(def.name), from+i) {
			return fmt.Errorf("seeding %s returned an unexpected record", def.name)
		}
	}
	return nil
}
