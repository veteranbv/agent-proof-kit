// Starter template for deterministic Go native fuzzing (testing.F).
// PR CI runs committed corpus (`go test ./...`) plus a short smoke pass targeting
// one package at a time (Go rejects `-fuzz` with multi-package `./...`):
//   go test -run=^$ -fuzz=^FuzzNormalizeIdempotent$ -fuzztime=3s .
// Weekly exploration runs `-fuzztime=60s` per package and commits new corpus entries.

package example

import (
	"strings"
	"testing"
)

func normalizeToken(raw string) string {
	return strings.Join(strings.Fields(strings.ToLower(strings.TrimSpace(raw))), " ")
}

func FuzzNormalizeIdempotent(f *testing.F) {
	f.Add("")
	f.Add("  Foo   BAR\tBaz  ")
	f.Add("already normalized")

	f.Fuzz(func(t *testing.T, raw string) {
		once := normalizeToken(raw)
		twice := normalizeToken(once)
		if twice != once {
			t.Fatalf("not idempotent for %q: once=%q twice=%q", raw, once, twice)
		}
	})
}
