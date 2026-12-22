module github.com/ruxbase/benchmarks/extensions/goapp

go 1.27

require github.com/AbdullahZaher/ruxbase v0.0.0

// The engine checkout is the additional Docker build context named "engine".
replace github.com/AbdullahZaher/ruxbase => /engine
