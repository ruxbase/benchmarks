package main

import (
	"context"
	"errors"
	"net/http"
	"sync"
	"sync/atomic"
	"time"
)

const (
	connectParallelism = 50
	reconnectGap       = 250 * time.Millisecond
	reconnectAttempts  = 5
	maxDrain           = 10 * time.Second
	duplicateGrace     = time.Second // how long clients listen for duplicates after the window
	backlogInterval    = 50 * time.Millisecond
	notDelivered       = int64(-1)
)

type realtimeResult struct {
	Clients          int            `json:"clients"`
	Connected        int            `json:"connected"`
	ConnectLatency   latencySummary `json:"connect_latency"`
	SubscribeLatency latencySummary `json:"subscribe_latency"`
	Events           int            `json:"events"`     // acknowledged publications
	Expected         int64          `json:"expected"`   // events × connected clients
	Delivered        int64          `json:"delivered"`  // distinct expected deliveries
	Missing          int64          `json:"missing"`    // expected but not delivered before the drain deadline
	Duplicates       int64          `json:"duplicates"` // repeated deliveries of the same event to a client
	Unexpected       int64          `json:"unexpected"` // record events that this trial did not publish or confirm
	Reconnects       int64          `json:"reconnects"`
	Recovered        int64          `json:"recovered"` // events published before a reconnected client was subscribed again and first delivered after that
	BacklogMax       int64          `json:"backlog_max"`
}

// fanout is the state of a realtime trial. Send times and receive times come
// from the same monotonic clock.
type fanout struct {
	e         *env
	errs      *errorLog
	start     time.Time
	sent      []atomic.Int64 // nanoseconds since start, by event; 0 before the publication
	acked     []atomic.Bool
	ackCount  atomic.Int64
	delivered atomic.Int64
	corrupt   atomic.Int64
	closed    atomic.Bool // the window has ended: a late event is missing, a repeated one a duplicate
	reconnect bool
}

type subscriber struct {
	f       *fanout
	user    user
	stream  *stream
	lastID  string
	latency []int64 // delivery latency in nanoseconds by event

	dropAfter            time.Duration // when to disconnect on purpose (0: never)
	awayUntil            int64
	duplicates, unknown  int64
	reconnects, replayed int64
	connect, subscribe   time.Duration
}

func (f *fanout) now() int64 { return int64(time.Since(f.start)) }

func (f *fanout) title(seq int) string { return "Event " + f.e.written("event", seq)[:26] }

func (s *subscriber) open(ctx context.Context) error {
	begin := time.Now()
	stream, err := s.f.e.api.connect(ctx, s.user.token, s.lastID)
	if err != nil {
		return err
	}
	s.connect = time.Since(begin)
	if s.subscribe, err = s.f.e.api.subscribe(ctx, stream, s.user.token, eventsTopic); err != nil {
		stream.close()
		return err
	}
	s.stream = stream
	return nil
}

// listen receives events until ctx ends. A lost connection is opened again with
// the id of the last record event, so that the server can replay the gap.
func (s *subscriber) listen(ctx context.Context) {
	for ctx.Err() == nil {
		stop := context.AfterFunc(ctx, s.stream.close)
		s.receive()
		stop()
		s.stream.close()
		if ctx.Err() != nil || !s.reopen(ctx) {
			return
		}
	}
}

func (s *subscriber) receive() {
	for {
		event, err := readFrame(s.stream.reader)
		if err != nil {
			return
		}
		switch event.event {
		case eventsTopic:
			s.lastID = event.id
			s.record(event)
		case resyncEventName:
			s.f.errs.add("realtime: the server required a resynchronization, events of the gap are not replayed")
		default:
			s.unknown++
		}
		if s.dropAfter > 0 && time.Since(s.f.start) >= s.dropAfter && s.lastID != "" {
			s.dropAfter = 0
			return
		}
	}
}

func (s *subscriber) record(event frame) {
	received := s.f.now()
	got, err := decode[recordEvent]([]byte(event.data))
	seq := got.Record.Seq
	if err != nil || got.Action != "create" || got.Record.Run != s.f.e.tag || seq == nil || *seq < 0 || *seq >= len(s.latency) || s.f.sent[*seq].Load() == 0 {
		s.unknown++
		return
	}
	if got.Record.Title != s.f.title(*seq) || got.Record.OwnerID != userID(*seq%userCount) {
		s.f.corrupt.Add(1)
		s.f.errs.add("realtime event: " + errMismatch.Error())
		return
	}
	if s.latency[*seq] != notDelivered {
		s.duplicates++
		return
	}
	if s.f.closed.Load() {
		return
	}
	sent := s.f.sent[*seq].Load()
	s.latency[*seq] = received - sent
	s.f.delivered.Add(1)
	if s.reconnects > 0 && sent < s.awayUntil {
		s.replayed++
	}
}

func (s *subscriber) reopen(ctx context.Context) bool {
	for range reconnectAttempts {
		select {
		case <-ctx.Done():
			return false
		case <-time.After(reconnectGap):
		}
		if err := s.open(ctx); err != nil {
			s.f.errs.add("reconnect: " + err.Error())
			continue
		}
		s.awayUntil = s.f.now()
		s.reconnects++
		return true
	}
	return false
}

func (e *env) realtimeClients() int { return orDefault(e.spec.Options.Clients, defaultClients) }

// realtimeAccounts are the subscriber accounts of the trial; clients share them in turn.
func (e *env) realtimeAccounts() []user {
	return e.subscribers()[:min(e.realtimeClients(), userCount)]
}

func (e *env) runRealtime(ctx context.Context, reconnect bool, tokenCache string) (*result, error) {
	rate := orDefault(e.spec.Options.Rate, defaultRate)
	clients := e.realtimeClients()
	// The timed window bounds the publications, whatever options.events asks for.
	events := max(int(int64(rate)*e.spec.DurationMS/1000), 1)
	if e.spec.Options.Events > 0 {
		events = min(events, e.spec.Options.Events)
	}
	if clients*events > maxDeliveries {
		return nil, errors.New("options.clients × events is too large")
	}
	f := &fanout{e: e, errs: &errorLog{}, start: time.Now(), sent: make([]atomic.Int64, events), acked: make([]atomic.Bool, events), reconnect: reconnect}
	accounts := e.realtimeAccounts()
	if err := e.api.useTokens(ctx, subscribersCollection, accounts, tokenCache); err != nil {
		return nil, err
	}
	subscribers := f.connectAll(ctx, accounts, clients, events)
	if len(subscribers) == 0 {
		return nil, errors.New("no realtime client could connect and subscribe")
	}

	listenCtx, stopListening := context.WithCancel(ctx)
	defer stopListening()
	window := timing{started: time.Now()}
	cpu := processCPU()
	f.start = window.started
	f.planReconnects(subscribers, time.Duration(events)*time.Second/time.Duration(rate))
	var listeners sync.WaitGroup
	for _, s := range subscribers {
		listeners.Go(func() { s.listen(listenCtx) })
	}
	backlog := f.watchBacklog(listenCtx, len(subscribers))
	publications, dropped := f.publish(ctx, rate)
	f.drain(ctx, len(subscribers))
	window.ended = time.Now()
	window.cpuMicros = processCPU() - cpu
	f.closed.Store(true)
	select {
	case <-ctx.Done():
	case <-time.After(duplicateGrace):
	}
	stopListening()
	listeners.Wait()

	return f.result(subscribers, clients, publications, dropped, <-backlog, window), nil
}

func (f *fanout) connectAll(ctx context.Context, accounts []user, clients, events int) []*subscriber {
	all := make([]*subscriber, clients)
	slots := make(chan struct{}, connectParallelism)
	var wg sync.WaitGroup
	for i := range all {
		wg.Go(func() {
			slots <- struct{}{}
			defer func() { <-slots }()
			s := &subscriber{f: f, user: accounts[i%len(accounts)], latency: make([]int64, events)}
			for seq := range s.latency {
				s.latency[seq] = notDelivered
			}
			if err := s.open(ctx); err != nil {
				f.errs.add(err.Error())
				return
			}
			all[i] = s
		})
	}
	wg.Wait()
	connected := all[:0]
	for _, s := range all {
		if s != nil {
			connected = append(connected, s)
		}
	}
	return connected
}

// planReconnects drops every client once, spread over the middle half of the window.
func (f *fanout) planReconnects(subscribers []*subscriber, window time.Duration) {
	if !f.reconnect {
		return
	}
	for i, s := range subscribers {
		s.dropAfter = window/4 + window/2*time.Duration(i)/time.Duration(len(subscribers))
	}
}

// publish creates the events at the fixed rate with at most concurrency writers.
// An event whose turn comes while all writers are busy is dropped, not delayed.
func (f *fanout) publish(ctx context.Context, rate int) (*tally, int64) {
	total := &tally{}
	var mu sync.Mutex
	var dropped int64
	var wg sync.WaitGroup
	slots := make(chan struct{}, f.e.spec.Concurrency)
	for seq := range f.sent {
		due := f.start.Add(time.Duration(seq) * time.Second / time.Duration(rate))
		select {
		case <-ctx.Done():
			dropped++
			continue
		case <-time.After(time.Until(due)):
		}
		select {
		case slots <- struct{}{}:
		default:
			dropped++
			continue
		}
		wg.Go(func() {
			defer func() { <-slots }()
			o := f.publishOne(ctx, seq)
			mu.Lock()
			defer mu.Unlock()
			total.add(o)
			f.errs.add(o.note)
		})
	}
	wg.Wait()
	return total, dropped
}

func (f *fanout) publishOne(ctx context.Context, seq int) outcome {
	u := seq % userCount
	title := f.title(seq)
	f.sent[seq].Store(max(f.now(), 1))
	r := f.e.send(ctx, http.MethodPost, recordsPath(eventsCollection), u,
		map[string]any{"owner_id": userID(u), "title": title, "run": f.e.tag, "seq": seq})
	o := evaluate("POST event", r, http.StatusOK, func(body []byte) error {
		got, err := decode[item](body)
		if err != nil {
			return err
		}
		return expect(got.Title == title && got.OwnerID == userID(u))
	})
	if o.kind == outcomeValid {
		f.acked[seq].Store(true)
		f.ackCount.Add(1)
	}
	return o
}

// watchBacklog samples how many acknowledged events are still on their way.
func (f *fanout) watchBacklog(ctx context.Context, clients int) <-chan int64 {
	peak := make(chan int64, 1)
	go func() {
		ticker := time.NewTicker(backlogInterval)
		defer ticker.Stop()
		var highest int64
		for {
			select {
			case <-ctx.Done():
				peak <- highest
				return
			case <-ticker.C:
				highest = max(highest, f.ackCount.Load()*int64(clients)-f.delivered.Load())
			}
		}
	}()
	return peak
}

func (f *fanout) drain(ctx context.Context, clients int) {
	deadline := time.Now().Add(min(maxDrain, f.e.spec.timeout()))
	for time.Now().Before(deadline) && ctx.Err() == nil && f.delivered.Load() < f.ackCount.Load()*int64(clients) {
		time.Sleep(5 * time.Millisecond)
	}
}

// result counts one operation for each expected delivery: a delivery is a valid
// operation, a missing one is a timeout. Failed publications and connections are
// added to the error counters. Latency is the delivery latency.
func (f *fanout) result(subscribers []*subscriber, clients int, publications *tally, dropped int64, backlog int64, window timing) *result {
	rt := &realtimeResult{Clients: clients, Connected: len(subscribers), Events: int(f.ackCount.Load()), BacklogMax: backlog}
	rt.Expected = int64(rt.Events) * int64(rt.Connected)
	connects, subscribes := &histogram{}, &histogram{}
	total := &tally{statuses: publications.statuses}
	for _, s := range subscribers {
		connects.record(s.connect.Microseconds())
		subscribes.record(s.subscribe.Microseconds())
		rt.Duplicates += s.duplicates
		rt.Unexpected += s.unknown
		rt.Reconnects += s.reconnects
		rt.Recovered += s.replayed
		for seq, latency := range s.latency {
			switch {
			case latency == notDelivered:
			case f.acked[seq].Load():
				rt.Delivered++
				total.latency.record(latency / 1000)
			default:
				rt.Unexpected++
			}
		}
	}
	corrupt := f.corrupt.Load()
	rt.Missing = rt.Expected - rt.Delivered
	rt.ConnectLatency, rt.SubscribeLatency = connects.summary(), subscribes.summary()
	total.kinds = publications.kinds
	total.kinds[outcomeValid] = rt.Delivered
	total.kinds[outcomeIncorrectBody] += corrupt
	total.kinds[outcomeTimeout] += max(rt.Missing-corrupt, 0)
	total.kinds[outcomeTransport] += int64(clients - rt.Connected)
	r := buildResult(f.e.spec, total, window, f.errs.list())
	r.Dropped, r.Realtime, r.ThroughputKind = dropped, rt, offeredBound
	return &r
}
