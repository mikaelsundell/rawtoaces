# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the rawtoaces project.

"""Serial conversion service retaining native caches between requests."""

import json
import os
import sys

from .jobs import ConversionOptions, convert


def main():
    converter, batch_key = None, None
    # Reserve stdout for replies, including when native libraries print directly
    # to file descriptor 1. All conversion diagnostics go to stderr instead.
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1) as replies:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        import rawtoaces

        for line in sys.stdin:
            job = json.loads(line)
            result = {"job_id": job["job_id"], "success": False, "error": ""}
            try:
                key = (job.get("batch_id"), job["options"])
                if converter is None or key[0] is None or key != batch_key:
                    converter = rawtoaces.ImageConverter()
                    batch_key = key
                output = convert(job["filename"], ConversionOptions(job["options"]), converter)
                print("Saved: " + str(output), flush=True)
                result["success"] = True
            except Exception as error:
                result["error"] = str(error)
            replies.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
