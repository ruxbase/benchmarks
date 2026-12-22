// Command goapp is the stock Ruxbase binary plus the Go extensions of the
// ext_go_* scenarios (extensions.go).
//
// Everything except the registerExtensions call mirrors examples/base/main.go of the
// engine at commit 45184bc3ee5eb05ea30e58bac8374c1bd958febf.
package main

import (
	"log"
	"net/http"
	"os"
	"path/filepath"
	"strconv"

	"github.com/AbdullahZaher/ruxbase"
	"github.com/AbdullahZaher/ruxbase/apis"
	"github.com/AbdullahZaher/ruxbase/core"
	"github.com/AbdullahZaher/ruxbase/plugins/jsvm"
	"github.com/AbdullahZaher/ruxbase/plugins/migratecmd"
	"github.com/AbdullahZaher/ruxbase/tools/hook"
	"github.com/AbdullahZaher/ruxbase/tools/osutils"
)

func main() {
	// ruxbase: ruxbase.New instead of pocketbase.New
	app := ruxbase.New()

	// ---------------------------------------------------------------
	// Optional plugin flags:
	// ---------------------------------------------------------------

	var hooksDir string
	app.RootCmd.PersistentFlags().StringVar(
		&hooksDir,
		"hooksDir",
		"",
		"the directory with the JS app hooks",
	)

	var hooksWatch bool
	app.RootCmd.PersistentFlags().BoolVar(
		&hooksWatch,
		"hooksWatch",
		true,
		"auto restart the app on pb_hooks file change; it has no effect on Windows",
	)

	var hooksPool int
	app.RootCmd.PersistentFlags().IntVar(
		&hooksPool,
		"hooksPool",
		15,
		"the total prewarm goja.Runtime instances for the JS app hooks execution",
	)

	var migrationsDir string
	app.RootCmd.PersistentFlags().StringVar(
		&migrationsDir,
		"migrationsDir",
		"",
		"the directory with the user defined migrations",
	)

	var automigrate bool
	app.RootCmd.PersistentFlags().BoolVar(
		&automigrate,
		"automigrate",
		true,
		"enable/disable auto migrations",
	)

	var publicDir string
	app.RootCmd.PersistentFlags().StringVar(
		&publicDir,
		"publicDir",
		defaultPublicDir(),
		"the directory to serve static files",
	)

	var indexFallback bool
	app.RootCmd.PersistentFlags().BoolVar(
		&indexFallback,
		"indexFallback",
		true,
		"fallback the request to index.html on missing static path, e.g. when pretty urls are used with SPA",
	)

	app.RootCmd.ParseFlags(os.Args[1:])

	// ---------------------------------------------------------------
	// Plugins and hooks:
	// ---------------------------------------------------------------

	// load jsvm (pb_hooks and pb_migrations)
	jsvm.MustRegister(app, jsvm.Config{
		MigrationsDir: migrationsDir,
		HooksDir:      hooksDir,
		HooksWatch:    hooksWatch,
		HooksPoolSize: hooksPool,
	})

	// migrate command (with js templates)
	migratecmd.MustRegister(app, app.RootCmd, migratecmd.Config{
		TemplateLang: migratecmd.TemplateLangJS,
		Automigrate:  automigrate,
		Dir:          migrationsDir,
	})

	// ruxbase: only an isolated qualification deployment should enable this route.
	archiveDir := os.Getenv("RUXBASE_REALTIME_QUALIFICATION_ARCHIVE_DIR")
	if archiveDir != "" {
		enabled, err := strconv.ParseBool(os.Getenv("RUXBASE_REALTIME_QUALIFICATION_OBSERVER"))
		if err != nil || !enabled || !filepath.IsAbs(archiveDir) {
			log.Fatal("qualification archive requires an enabled observer and an absolute private directory")
		}
	}
	if value := os.Getenv("RUXBASE_REALTIME_QUALIFICATION_OBSERVER"); value != "" {
		enabled, err := strconv.ParseBool(value)
		if err != nil {
			log.Fatal("RUXBASE_REALTIME_QUALIFICATION_OBSERVER must be a boolean")
		}
		if enabled {
			app.OnServe().BindFunc(func(e *core.ServeEvent) error {
				observer, err := apis.BindRealtimeQualificationObserver(e.App, e.Router, apis.RealtimeObserverConfig{ArchiveDirectory: archiveDir})
				if err != nil {
					return err
				}
				app.OnTerminate().BindFunc(func(te *core.TerminateEvent) error {
					observer.Unbind()
					return te.Next()
				})
				return e.Next()
			})
		}
	}

	// ruxbase: there is no update command (it downloads the PocketBase releases)
	// static route to serves files from the provided public dir
	// (if publicDir exists and the route path is not already defined)
	app.OnServe().Bind(&hook.Handler[*core.ServeEvent]{
		Func: func(e *core.ServeEvent) error {
			if !e.Router.HasRoute(http.MethodGet, "/{path...}") {
				e.Router.GET("/{path...}", apis.Static(os.DirFS(publicDir), indexFallback))
			}

			return e.Next()
		},
		Priority: 999, // execute as latest as possible to allow users to provide their own route
	})

	registerExtensions(app)

	if err := app.Start(); err != nil {
		log.Fatal(err)
	}
}

// the default pb_public dir location is relative to the executable
func defaultPublicDir() string {
	if osutils.IsProbablyGoRun() {
		return "./pb_public"
	}

	return filepath.Join(os.Args[0], "../pb_public")
}
