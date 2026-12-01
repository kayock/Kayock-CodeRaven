package store

import (
	"os"
	"sync"
)

var (
	mu      sync.Mutex
	account Account
)

type Counter struct {
	mu sync.Mutex
	n  int
}

func (c Counter) Inc() {
	c.mu.Lock()
	c.n++
	c.mu.Unlock()
}

func ReadConfig(base, name string) ([]byte, error) {
	data, err := os.ReadFile(base + "/" + name)
	return data, err
}

func ProcessFiles(paths []string) error {
	for _, p := range paths {
		f, err := os.Open(p)
		if err != nil {
			return err
		}
		defer f.Close()
		buf := make([]byte, 16)
		_, _ = f.Read(buf)
	}
	return nil
}

func Refresh(db *sql.DB) error {
	_, err := db.Exec("UPDATE accounts SET refreshed = 1")
	return err
}

var _ = mu // keep import used; account protected by mu in production code
