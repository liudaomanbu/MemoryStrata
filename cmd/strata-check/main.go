// Command strata-check exercises two physical backends on synthetic data only.
package main

import (
	"flag"
	"fmt"
	"os"

	"memorystrata/internal/experiment"
)

func run(dir string) error {
	if dir == "" {
		temp, err := os.MkdirTemp("", "strata-check-")
		if err != nil {
			return err
		}
		defer os.RemoveAll(temp)
		dir = temp
	} else if err := os.Mkdir(dir, 0700); err != nil {
		return err
	}
	return experiment.Run(dir, os.Stdout)
}

func main() {
	out := flag.String("out", "", "keep synthetic artifacts in this NEW directory")
	flag.Parse()
	if flag.NArg() != 0 {
		flag.Usage()
		os.Exit(2)
	}
	if err := run(*out); err != nil {
		fmt.Fprintln(os.Stderr, "FAIL:", err)
		os.Exit(1)
	}
}
