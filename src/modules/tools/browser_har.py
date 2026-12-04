"""Disk-backed browser capture records and atomic HAR publication."""

import json
import os
import tempfile
from pathlib import Path

BODY_LIMIT = 1024 * 1024


class HarEntries:
    """Append entries without retaining captured response bodies in memory."""

    def __init__(self, directory):
        stream = tempfile.NamedTemporaryFile(dir=directory, prefix="har_entries_", suffix=".jsonl", delete=False)
        self.path = Path(stream.name)
        stream.close()
        self.count = 0

    def append(self, entry):
        with self.path.open("a", encoding="utf-8") as stream:
            json.dump(entry, stream, ensure_ascii=False)
            stream.write("\n")
        self.count += 1

    def __len__(self):
        return self.count

    def __iter__(self):
        with self.path.open(encoding="utf-8") as stream:
            for line in stream:
                yield json.loads(line)

    def publish(self, path, dropped=0):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=Path(path).parent,
                                             delete=False) as stream:
                temporary = stream.name
                stream.write('{\n  "log": {\n    "version": "1.2",\n    "creator": '
                             '{"name": "Cyber-AutoAgent", "version": "1"},\n    "entries": [\n')
                for index, entry in enumerate(self):
                    if index:
                        stream.write(",\n")
                    for chunk in json.JSONEncoder(indent=2, ensure_ascii=False).iterencode(entry):
                        stream.write(chunk)
                stream.write('\n    ],\n    "_dropped_captures": ' + str(dropped) + '\n  }\n}\n')
            os.replace(temporary, path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
