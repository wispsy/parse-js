"""Measure parsing wall time and Python allocation peak on a reproducible workload."""

import argparse
import json
import statistics
import time
import tracemalloc

from parse_js import parse_module


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--units", type=int, default=300)
    cli.add_argument("--runs", type=int, default=5)
    args = cli.parse_args()
    if args.units < 1 or args.runs < 1:
        cli.error("units and runs must be positive")
    source = "\n".join(
        f"""export class Counter{index} {{
  #values = [];
  add(item) {{ this.#values.push(item?.value ?? 0); }}
  async result(read) {{
    const [head, ...tail] = this.#values;
    const test = /[a-z]+/iu;
    return `result: ${{test.test(await read(head))}} (${{tail.length}})`;
  }}
}}"""
        for index in range(args.units)
    )
    parse_module(source)
    seconds = []
    for _ in range(args.runs):
        start = time.perf_counter()
        parse_module(source)
        seconds.append(time.perf_counter() - start)
    tracemalloc.start()
    parse_module(source)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    median = statistics.median(seconds)
    print(
        json.dumps(
            {
                "units": args.units,
                "runs": args.runs,
                "bytes": len(source.encode()),
                "median_seconds": round(median, 4),
                "bytes_per_second": round(len(source) / median),
                "traced_peak_bytes": peak,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
