package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"slices"
	"strings"
	"time"
)

const (
	contractSchema = 1
	tenantCount    = 100
	userCount      = tenantCount * 2
	maxPosts       = 1_000_000
	minPosts       = 1000
	maxConcurrency = 1000
	maxDuration    = 10 * time.Minute

	defaultClients  = 50
	maxClients      = 1000
	defaultRate     = 20
	maxRate         = 1000
	maxDeliveries   = 5_000_000
	defaultPasses   = 16
	maxPoolRecords  = 1_000_000
	maxBatchRecords = 50
	defaultBatch    = 10
)

type options struct {
	Scenarios     []string `json:"scenarios"`
	AdminEmail    string   `json:"admin_email"`
	AdminPassword string   `json:"admin_password"`

	// realtime scenarios
	Clients int `json:"clients"`
	Events  int `json:"events"`
	Rate    int `json:"rate"`

	// prepare: sizes of the single-use pools
	DeletePool  int `json:"delete_pool"`
	CascadePool int `json:"cascade_pool"`

	PatchPasses int `json:"patch_passes"` // how often a run may patch the same record
	BatchSize   int `json:"batch_size"`   // records of one batch_create operation
}

type spec struct {
	Schema      int     `json:"schema"`
	TrialID     string  `json:"trial_id"`
	Scenario    string  `json:"scenario"`
	Model       string  `json:"model"`
	Concurrency int     `json:"concurrency"`
	DurationMS  int64   `json:"duration_ms"`
	Requests    int64   `json:"requests"`
	WarmupMS    int64   `json:"warmup_ms"`
	Seed        uint64  `json:"seed"`
	TimeoutMS   int64   `json:"timeout_ms"`
	BaseURL     string  `json:"base_url"`
	PostCount   int     `json:"post_count"`
	FixtureSeed uint64  `json:"fixture_seed"`
	UsersFile   string  `json:"users_file"`
	Options     options `json:"options"`
}

func readSpec(r io.Reader) (spec, error) {
	var s spec
	decoder := json.NewDecoder(io.LimitReader(r, 1<<20))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&s); err != nil {
		return s, fmt.Errorf("invalid spec: %w", err)
	}
	if s.TimeoutMS == 0 {
		s.TimeoutMS = 10_000
	}
	s.BaseURL = strings.TrimSuffix(s.BaseURL, "/")
	return s, s.validateTarget()
}

// validateTarget checks what every subcommand needs.
func (s spec) validateTarget() error {
	target, err := url.Parse(s.BaseURL)
	switch {
	case s.Schema != contractSchema:
		return errors.New("unsupported spec schema")
	case err != nil || target.Scheme != "http" || target.Host == "" || target.User != nil ||
		target.Path != "" || target.RawQuery != "" || target.Fragment != "":
		return errors.New("base_url must be a plain http origin")
	case s.PostCount < minPosts || s.PostCount > maxPosts || s.PostCount%tenantCount != 0:
		return fmt.Errorf("post_count must be a multiple of %d from %d to %d", tenantCount, minPosts, maxPosts)
	case s.FixtureSeed > 1<<32-1:
		return errors.New("fixture_seed out of range")
	case s.TimeoutMS < 1 || s.TimeoutMS > 120_000:
		return errors.New("timeout_ms must be from 1 to 120000")
	case s.UsersFile == "":
		return errors.New("users_file is required")
	}
	return s.Options.validate()
}

func (o options) validate() error {
	switch {
	case o.Clients < 0 || o.Clients > maxClients:
		return fmt.Errorf("options.clients must be at most %d", maxClients)
	case o.Rate < 0 || o.Rate > maxRate:
		return fmt.Errorf("options.rate must be at most %d", maxRate)
	case o.Events < 0 || o.Events > maxDeliveries:
		return errors.New("options.events out of range")
	case o.DeletePool < 0 || o.DeletePool > maxPoolRecords || o.CascadePool < 0 || o.CascadePool > maxPoolRecords:
		return errors.New("pool size out of range")
	case o.PatchPasses < 0 || o.PatchPasses > 1000:
		return errors.New("options.patch_passes out of range")
	case o.BatchSize < 0 || o.BatchSize > maxBatchRecords:
		return fmt.Errorf("options.batch_size must be at most %d", maxBatchRecords)
	}
	return nil
}

// validateRun refuses a warm-up: it would fall between the resource sample taken
// before the run and the measured window. The warmup command does it.
func (s spec) validateRun() error {
	if s.WarmupMS != 0 {
		return errors.New("run needs warmup_ms 0; use the warmup command")
	}
	return s.validateTrial()
}

// validateTrial checks what warmup and run need.
func (s spec) validateTrial() error {
	def, known := scenarios[s.Scenario]
	switch {
	case !known:
		return errors.New("unknown scenario")
	case s.Options.AdminEmail != "" || s.Options.AdminPassword != "":
		return errors.New("a trial does not accept admin credentials")
	case s.TrialID == "":
		return errors.New("trial_id is required")
	case s.Concurrency < 1 || s.Concurrency > maxConcurrency:
		return fmt.Errorf("concurrency must be from 1 to %d", maxConcurrency)
	case s.WarmupMS < 0 || time.Duration(s.WarmupMS)*time.Millisecond > maxDuration:
		return errors.New("warmup_ms out of range")
	case s.Model == "duration":
		if s.DurationMS < 1 || time.Duration(s.DurationMS)*time.Millisecond > maxDuration || s.Requests != 0 {
			return errors.New("the duration model needs duration_ms (at most 10 minutes) and requests 0")
		}
	case s.Model == "count":
		if s.Requests < 1 || s.DurationMS != 0 {
			return errors.New("the count model needs requests and duration_ms 0")
		}
		if def.realtime {
			return errors.New("realtime scenarios support only the duration model")
		}
	default:
		return errors.New("model must be duration or count")
	}
	return nil
}

// validateAdmin checks what prepare and check need.
func (s spec) validateAdmin() error {
	if s.Options.AdminEmail == "" || s.Options.AdminPassword == "" {
		return errors.New("options.admin_email and options.admin_password are required")
	}
	if len(s.Options.Scenarios) == 0 {
		return errors.New("options.scenarios is required")
	}
	for i, name := range s.Options.Scenarios {
		if _, known := scenarios[name]; !known || slices.Contains(s.Options.Scenarios[:i], name) {
			return errors.New("options.scenarios has an unknown or repeated scenario")
		}
	}
	return nil
}

func (s spec) timeout() time.Duration { return time.Duration(s.TimeoutMS) * time.Millisecond }

func orDefault(value, fallback int) int {
	if value == 0 {
		return fallback
	}
	return value
}
