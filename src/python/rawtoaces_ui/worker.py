# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

"""Serial conversion service retaining native caches between requests."""

import json
import os
import sys

from .jobs import ConversionOptions, convert


def main():
    # Reserve stdout for replies, including when native libraries print directly
    # to file descriptor 1. All conversion diagnostics go to stderr instead.
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1) as replies:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        for line in sys.stdin:
            job = json.loads(line)
            result = {"job_id": job["job_id"], "success": False, "error": ""}
            try:
                output = convert(job["filename"], ConversionOptions(job["options"]))
                print("Saved: " + str(output), flush=True)
                result["success"] = True
            except Exception as error:
                result["error"] = str(error)
            replies.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
