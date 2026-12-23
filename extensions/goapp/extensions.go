package main

import (
	"net/http"
	"strconv"

	"github.com/AbdullahZaher/ruxbase/core"
	"github.com/AbdullahZaher/ruxbase/tools/hook"
)

const (
	maxRouteN     = 1_000_000
	keyHeader     = "X-Sh-Key"
	keyStoreName  = "shKey"
	hookedRecords = "sh_go_items"
)

// registerExtensions adds the Go route, middleware and hook. Each has the same
// contract as its JS counterpart in ../js/singlehost.pb.js.
func registerExtensions(app core.App) {
	app.OnServe().BindFunc(func(e *core.ServeEvent) error {
		e.Router.GET("/api/sh/go/route", squareRoute)
		e.Router.GET("/api/sh/go/middleware", keyRoute).Bind(requireKey())
		return e.Next()
	})

	app.OnRecordCreateRequest(hookedRecords).BindFunc(func(e *core.RecordRequestEvent) error {
		e.Record.Set("stamp", "go:"+e.Record.GetString("title"))
		return e.Next()
	})
}

func squareRoute(e *core.RequestEvent) error {
	n, err := strconv.Atoi(e.Request.URL.Query().Get("n"))
	if err != nil || n < 0 || n > maxRouteN {
		return e.BadRequestError("n must be an integer from 0 to 1000000", err)
	}
	return e.JSON(http.StatusOK, map[string]any{"runtime": "go", "n": n, "square": n * n})
}

func keyRoute(e *core.RequestEvent) error {
	return e.JSON(http.StatusOK, map[string]any{"runtime": "go", "key": e.Get(keyStoreName)})
}

func requireKey() *hook.Handler[*core.RequestEvent] {
	return &hook.Handler[*core.RequestEvent]{
		Id: "shRequireKey",
		Func: func(e *core.RequestEvent) error {
			key := e.Request.Header.Get(keyHeader)
			if key == "" {
				return e.ForbiddenError("missing diagnostic key", nil)
			}
			e.Set(keyStoreName, "go:"+key)
			return e.Next()
		},
	}
}
