"""Run from repo root with pyshp 2.3.1 and the Census cb_2024_us_state_500k.zip path."""
import sys
from pathlib import Path

import numpy as np
import shapefile


def main(archive):
    states = {}
    with shapefile.Reader(archive) as reader:
        for record in reader.iterShapeRecords():
            if int(record.record.STATEFP) > 56:  # exclude territories
                continue
            # Store directed ring edges in millionths of a degree. Never join
            # the last vertex of one island to the first vertex of another.
            shape = record.shape
            points = np.rint(np.asarray(shape.points) * 1e6).astype(np.int32)
            edges = np.column_stack((points[:-1], points[1:]))
            states[record.record.STUSPS] = np.delete(edges, np.array(shape.parts[1:], dtype=int) - 1, axis=0)
    if len(states) != 51:
        raise SystemExit(f"Expected 50 states and DC, found {len(states)}.")
    np.savez_compressed(Path("data/us_boundaries.npz"), **states)


if __name__ == "__main__":
    main(sys.argv[1])
