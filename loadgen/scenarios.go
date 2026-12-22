package main

import (
	"context"
	"errors"
)

// scenarioDef binds a scenario name of configs/single-host.json to its operation.
type scenarioDef struct {
	collections []string // sh_* collections that prepare must have created
	mutating    bool
	realtime    bool
	anonymous   bool // needs no fixture user tokens
	op          func(e *env) operation
	probe       probe
}

func read(op func(e *env, ctx context.Context, w *worker) outcome, p probe, collections ...string) scenarioDef {
	return scenarioDef{op: func(e *env) operation {
		return func(ctx context.Context, w *worker) outcome { return op(e, ctx, w) }
	}, probe: p, collections: collections}
}

func write(op func(e *env) operation, p probe, collections ...string) scenarioDef {
	return scenarioDef{op: op, probe: p, collections: collections, mutating: true}
}

func (d scenarioDef) withoutUsers() scenarioDef {
	d.anonymous = true
	return d
}

func deleteOp(collection, prefix string) func(e *env) operation {
	return func(e *env) operation { return e.remove(newSinglePool(e.rows(collection)), collection, prefix) }
}

func itemOp(collection, stamp string) func(e *env) operation {
	return func(e *env) operation { return e.createItem(collection, stamp) }
}

func mixedOp(readPercent int) scenarioDef {
	return write(func(e *env) operation { return e.mixed(readPercent) }, both(probeCanonical, probeCreatedPosts), createdPosts)
}

func extension(runtime string) (route, hook, middleware scenarioDef) {
	collection := "sh_" + runtime + "_items"
	route = scenarioDef{op: func(e *env) operation { return e.extRoute(runtime) }, probe: probeExtension(runtime)}
	middleware = scenarioDef{op: func(e *env) operation { return e.extMiddleware(runtime) }, probe: probeExtension(runtime)}
	hook = write(itemOp(collection, runtime+":"), both(probeExtension(runtime), probeOwned(collection, runtime+":")), collection)
	return route.withoutUsers(), hook, middleware.withoutUsers()
}

func buildScenarios() map[string]scenarioDef {
	jsRoute, jsHook, jsMiddleware := extension("js")
	goRoute, goHook, goMiddleware := extension("go")
	return map[string]scenarioDef{
		"read_one":    read((*env).readOne, probeCanonical),
		"random_read": read((*env).randomRead, probeCanonical),
		"list":        read((*env).list, probeCanonical),
		"create":      write(func(e *env) operation { return e.create }, probeCreatedPosts, createdPosts),
		"patch":       write(func(e *env) operation { return e.patch }, probeCanonical),
		"patch_multi": write(func(e *env) operation { return e.patchMulti }, probeCanonical),
		"delete": write(deleteOp(deletesCollection, itemPrefix(deletesCollection)),
			probeOwned(deletesCollection, ""), deletesCollection),
		"cascade_delete": write(deleteOp(parentsCollection, itemPrefix(parentsCollection)),
			both(probeOwned(parentsCollection, ""), probeCascade), parentsCollection, childrenCollection),
		"batch_create": write(func(e *env) operation { return e.batchCreate }, both(probeCreatedPosts, probeBatch), createdPosts),

		"paginate":          read((*env).paginate, probeCanonical),
		"deep_paginate":     read((*env).deepPaginate, probeShared(publicCollection, true), publicCollection).withoutUsers(),
		"list_total":        read((*env).listTotal, probeCanonical),
		"filtered":          read((*env).filtered, probeCanonical),
		"filter_nonindexed": read((*env).filterNonIndexed, probeCanonical),
		"filter_multi":      read((*env).filterMulti, probeCanonical),
		"sort":              read((*env).sorted, probeCanonical),
		"text_search":       read((*env).textSearch, probeCanonical),
		"expand":            read((*env).expand, both(probeCanonical, probeExpand)),
		"expand_nested":     read((*env).expandNested, both(probeCanonical, probeExpand)),
		"count":             read((*env).count, probeCanonical),
		"aggregate":         read((*env).aggregate, probeStats, statsView),

		"register":      write(func(e *env) operation { return e.register }, probeRegister, accountsCollection).withoutUsers(),
		"auth_password": read((*env).authPassword, probeAuth),
		"token_refresh": read((*env).tokenRefresh, probeAuth),
		"auth_read":     read((*env).authRead, probeAuth),
		"auth_write":    write(itemOp(notesCollection, ""), probeOwned(notesCollection, ""), notesCollection),

		"rules_public": scenarioDef{op: func(e *env) operation { return e.sharedList(publicCollection, true) },
			probe: probeShared(publicCollection, true), collections: []string{publicCollection}}.withoutUsers(),
		"rules_authenticated": {op: func(e *env) operation { return e.sharedList(authenticatedCollection, false) },
			probe: probeShared(authenticatedCollection, false), collections: []string{authenticatedCollection}},
		"rules_owner": {op: func(e *env) operation { return e.ownList(ownedCollection) },
			probe: probeOwned(ownedCollection, ""), collections: []string{ownedCollection}},
		"rules_tenant": read((*env).tenantList, probeCanonical),
		"rules_rls": {op: func(e *env) operation { return e.ownList(rlsCollection) },
			probe: both(probeStrictRLS, probeOwned(rlsCollection, "")), collections: []string{rlsCollection}},
		"rules_relation": {op: func(e *env) operation { return e.ownList(relatedCollection) },
			probe: probeRelated, collections: []string{relatedCollection}},

		"mixed_95_5":  mixedOp(95),
		"mixed_80_20": mixedOp(80),
		"mixed_50_50": mixedOp(50),
		"mixed_20_80": mixedOp(20),

		"realtime":           {realtime: true, mutating: true, probe: probeRealtime, collections: []string{subscribersCollection, eventsCollection}},
		"realtime_reconnect": {realtime: true, mutating: true, probe: probeRealtime, collections: []string{subscribersCollection, eventsCollection}},

		"ext_js_route": jsRoute, "ext_js_hook": jsHook, "ext_js_middleware": jsMiddleware,
		"ext_go_route": goRoute, "ext_go_hook": goHook, "ext_go_middleware": goMiddleware,
	}
}

var scenarios = buildScenarios()

// run executes one trial: sign in, read-only warm-up, timed window, read-back.
func run(ctx context.Context, s spec) (*result, error) {
	def := scenarios[s.Scenario]
	e, fingerprint, err := newEnv(s)
	if err != nil {
		return nil, err
	}
	if err := e.loadMeta(ctx); err != nil {
		return nil, err
	}
	if err := e.requirePrepared(def.collections); err != nil {
		return nil, err
	}
	if s.Scenario == "rules_rls" && e.meta[metaStrictRLS] != "true" {
		return nil, errors.New("the server was not in strict RLS mode when it was prepared or checked")
	}
	// The warm-up of a mutating or authentication scenario reads canonical posts.
	warmReads := def.mutating || s.Scenario == "auth_password" || s.Scenario == "token_refresh"
	if !def.anonymous || (warmReads && s.WarmupMS > 0) {
		if err := e.api.signIn(ctx, usersCollection, e.users, tokenCachePath(fingerprint)); err != nil {
			return nil, err
		}
	}
	if s.WarmupMS > 0 {
		op := e.randomRead
		if !warmReads {
			op = def.op(e)
		}
		runLoad(ctx, loadPlan{concurrency: s.Concurrency, duration: millis(s.WarmupMS), seed: ^s.Seed}, &errorLog{}, op)
	}
	if def.realtime {
		return e.runRealtime(ctx, s.Scenario == "realtime_reconnect", tokenCachePath(fingerprint+"-subscribers"))
	}

	errs := &errorLog{}
	total, window := runLoad(ctx, loadPlan{concurrency: s.Concurrency, duration: millis(s.DurationMS), requests: s.Requests, seed: s.Seed}, errs, def.op(e))
	failures := e.acks.verify(ctx, errs)
	r := buildResult(s, total, window, errs.list())
	r.SemanticFailures = failures
	return &r, nil
}
