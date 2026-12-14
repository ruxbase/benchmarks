// Disposable synthetic HTTP endpoint. No application data or privileged operation.
package main

import (
    "context"
    "crypto/subtle"
    "encoding/json"
    "flag"
    "fmt"
    "net"
    "net/http"
    "os"
    "os/signal"
    "regexp"
    "strings"
    "sync/atomic"
    "syscall"
    "time"
)

const port = "18491"
const capRequests = 70000
var private = []*net.IPNet{}

func init() {
    for _, cidr := range []string{"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"} {
        _, n, _ := net.ParseCIDR(cidr)
        private = append(private,n)
    }
}

func allowed(ip string) bool {
    p:=net.ParseIP(ip)
    if p==nil || p.To4()==nil { return false }
    for _, n:=range private { if n.Contains(p) { return true } }
    return false
}

func main() {
    bind:=flag.String("bind","","explicit bind IPv4")
    peer:=flag.String("peer","","explicit authorized peer IPv4")
    hosted:=flag.Bool("hosted",false,"hosted loopback diagnostic only")
    flag.Parse()
    if *hosted {
        if os.Getenv("GITHUB_ACTIONS")!="true" || os.Getenv("RUNNER_ENVIRONMENT")!="github-hosted" ||
            *bind!="127.0.0.1" || *peer!="127.0.0.1" { os.Exit(2) }
    } else if !allowed(*bind) || !allowed(*peer) || *bind==*peer { os.Exit(2) }
    key:=os.Getenv("BENCH_LINK_KEY")
    if !regexp.MustCompile("^[a-f0-9]{64}$").MatchString(key) { os.Exit(2) }
    payload:=strings.Repeat("r",1024)
    var total,accepted,denied atomic.Int64
    handler:=http.HandlerFunc(func(w http.ResponseWriter,r *http.Request){
        n:=total.Add(1)
        ip,_,err:=net.SplitHostPort(r.RemoteAddr)
        if n>capRequests || err!=nil || ip!=*peer || r.Method!="GET" ||
            r.URL.RequestURI()!="/probe" || r.ContentLength!=0 ||
            subtle.ConstantTimeCompare([]byte(r.Header.Get("X-Bench-Link")),[]byte(key))!=1 {
            denied.Add(1)
            http.Error(w,"refused",http.StatusForbidden)
            return
        }
        accepted.Add(1)
        w.Header().Set("Content-Type","text/plain")
        w.Header().Set("Content-Length","1024")
        _,_=w.Write([]byte(payload))
    })
    ln,err:=net.Listen("tcp4",net.JoinHostPort(*bind,port))
    if err!=nil { fmt.Fprintln(os.Stderr,"target bind failed"); os.Exit(2) }
    server:=&http.Server{Handler:handler,ReadHeaderTimeout:2*time.Second,ReadTimeout:3*time.Second,
        WriteTimeout:3*time.Second,IdleTimeout:5*time.Second,MaxHeaderBytes:4096}
    ctx,stop:=signal.NotifyContext(context.Background(),os.Interrupt,syscall.SIGTERM)
    defer stop()
    ctx,cancel:=context.WithTimeout(ctx,150*time.Second)
    defer cancel()
    done:=make(chan error,1)
    go func(){done<-server.Serve(ln)}()
    fmt.Println("READY")
    select {
    case <-ctx.Done():
        shutdown,c:=context.WithTimeout(context.Background(),3*time.Second)
        defer c()
        if server.Shutdown(shutdown)!=nil { _=server.Close() }
        <-done
    case err:=<-done:
        if err!=http.ErrServerClosed { os.Exit(2) }
    }
    _=json.NewEncoder(os.Stdout).Encode(map[string]any{
        "kind":"SYNTHETIC_LINK_TARGET","ranked_ready":false,"accepted":accepted.Load(),
        "denied":denied.Load(),"total":total.Load(),"hosted":*hosted})
}
