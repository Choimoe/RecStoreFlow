"""No Hadoop or running deployment required."""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from services.dataset.sources import prepare, resolve_hdfs

ROOT = "hdfs://cluster:8020/imports"


@patch.dict(os.environ, {"FLOW_HDFS_IMPORT": ROOT})
class DirectoryTests(unittest.TestCase):
    def load(self, contents, fmt="auto"):
        def run(args, limit, deadline):
            if args[0] == "-ls":
                return "".join(
                    f"-rw-r--r-- 1 u g {len(raw)} 2026-12-30 10:00 {ROOT}/dt=1/{name}\n"
                    for name, raw in contents.items()
                ).encode()
            return contents[args[1].split("/dt=1/")[1]]

        with patch("services.dataset.sources.dfs", side_effect=run):
            return prepare(SimpleNamespace(source="hdfs", path="dt=1/", format=fmt), None, None)

    def test_paths(self):
        for path in ("dt=1", "/imports/dt=1/", ROOT + "/dt=1"):
            self.assertEqual(resolve_hdfs(path), ROOT + "/dt=1")
        for path in (
            "../x",
            "/imports2",
            ROOT + "/../bad",
            "file:///imports/x",
            "hdfs://cluster:8021/imports/x",
            ROOT + "/%2e%2e",
            "a/*",
            "",
        ):
            with self.assertRaises(HTTPException):
                resolve_hdfs(path)

    def test_order_hidden_and_split(self):
        groups, info = self.load(
            {
                "b.csv": b"user,item,label\n1,1,0",
                "_SUCCESS": b"",
                "_tmp/part.csv": b"",
                ".a.csv": b"",
                "a.csv": b"user,item,label\n0,0,1",
            }
        )
        self.assertEqual(groups, {"train": [[0, 0, 1]], "validation": [[1, 1, 0]]})
        self.assertEqual(info["files"], 2)

    def test_directory_errors(self):
        raw = b"user,item,label\n0,0,1\n1,1,0"
        for contents in (
            {},
            {"a.csv": raw, "b.csv": raw},
            {"a.csv": raw, "b.csv": b"user,item,label,split\n1,2,0,train"},
            {"a.csv": raw, "b.parquet": b"bad"},
            {f"{i}.csv": raw for i in range(33)},
        ):
            with self.assertRaises(HTTPException):
                self.load(contents)
        self.assertEqual(self.load({"a.csv": raw, "b.parquet": b"bad"}, "csv")[1]["files"], 1)


if __name__ == "__main__":
    unittest.main()
