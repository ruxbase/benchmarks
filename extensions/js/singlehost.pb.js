/// <reference path="../pb_data/types.d.ts" />
// Diagnostic JS extensions of the single-host benchmark (ext_js_* scenarios).
// Each handler has the same contract as its Go counterpart in ../goapp/extensions.go.

// ext_js_route: a deterministic JSON route without database access.
routerAdd("GET", "/api/sh/js/route", (e) => {
    const n = parseInt(e.request.url.query().get("n"), 10)
    if (!(n >= 0 && n <= 1000000)) {
        throw new BadRequestError("n must be an integer from 0 to 1000000")
    }
    return e.json(200, { "runtime": "js", "n": n, "square": n * n })
})

// ext_js_middleware: the route middleware rejects requests without the key
// and hands a derived value to the handler.
routerAdd("GET", "/api/sh/js/middleware", (e) => {
    return e.json(200, { "runtime": "js", "key": e.get("shKey") })
}, (e) => {
    const key = e.request.header.get("X-Sh-Key")
    if (!key) {
        throw new ForbiddenError("missing diagnostic key")
    }
    e.set("shKey", "js:" + key)
    return e.next()
})

// ext_js_hook: the create request hook stamps the record before it is saved.
onRecordCreateRequest((e) => {
    e.record.set("stamp", "js:" + e.record.getString("title"))
    e.next()
}, "sh_js_items")
