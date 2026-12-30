"""Bounded snapshot inputs. Only server-configured HDFS roots are reachable."""

import base64
import csv
import io
import os
import re
import selectors
import subprocess
import time
from urllib.parse import urlsplit

from fastapi import HTTPException

CSV_LIMIT = 512 * 1024
LIMIT = 8 * 1024 * 1024
MAX_FILES = 32
COLUMNS = ["user", "item", "label"]


def safe_path(path):
    return re.fullmatch(r"[\w./=-]+", path) and "//" not in path and not set(path.split("/")) & {".", ".."}


def resolve_hdfs(path):
    base = os.getenv("FLOW_HDFS_IMPORT")
    if not base:
        raise HTTPException(409, "请先为数据集服务配置 FLOW_HDFS_IMPORT 导入根目录")
    root = urlsplit(base)
    if root.scheme not in ("", "hdfs", "file") or not root.path.startswith("/") or not safe_path(root.path):
        raise HTTPException(409, "FLOW_HDFS_IMPORT 应为绝对目录或 HDFS URI")
    if path.startswith("hdfs://"):
        if not re.fullmatch(r"hdfs://[\w.-]*(?::\d+)?/[\w./=-]*", path):
            raise HTTPException(422, "HDFS URI 格式不正确")
        target = urlsplit(path)
        if root.scheme == "file" or target.netloc != root.netloc:
            raise HTTPException(422, "集群必须与 FLOW_HDFS_IMPORT 一致，请使用同一集群或相对路径")
        path = target.path
    if not safe_path(path):
        raise HTTPException(422, "请填写文件或目录路径，不支持通配符和路径跳转")
    prefix = root.path.rstrip("/")
    absolute = path.rstrip("/") if path.startswith("/") else prefix + "/" + path.rstrip("/")
    if absolute != prefix and not absolute.startswith(prefix + "/"):
        raise HTTPException(422, "路径不在配置的导入目录内")
    return (root.scheme + "://" + root.netloc if root.scheme else "") + (absolute or "/")


def dfs(args, limit, deadline):
    # Stop reading at the limit even if a listed file has grown.
    try:
        with (
            subprocess.Popen(
                ["hdfs", "dfs", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            ) as proc,
            selectors.DefaultSelector() as poll,
        ):
            try:
                poll.register(proc.stdout, selectors.EVENT_READ)
                data = bytearray()
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not poll.select(min(30, left)):
                        raise HTTPException(504, "HDFS 读取超时，请缩小导入范围")
                    block = os.read(proc.stdout.fileno(), 65536)
                    if not block:
                        break
                    data.extend(block)
                    if len(data) > limit:
                        raise HTTPException(413, "文件或目录清单过大，请缩小导入范围")
                if proc.wait(timeout=5):
                    raise HTTPException(422, "HDFS 读取失败，请检查路径、访问权限和客户端配置")
                return bytes(data)
            finally:
                if proc.poll() is None:
                    proc.kill()
    except FileNotFoundError as error:
        raise HTTPException(409, "数据集服务未找到 hdfs 命令") from error
    except (OSError, subprocess.SubprocessError) as error:
        raise HTTPException(422, "HDFS 客户端执行失败") from error


def hdfs_files(path, fmt):
    location = resolve_hdfs(path)
    deadline = time.monotonic() + 180
    listing = dfs(["-ls", "-R", location], CSV_LIMIT, deadline)
    selected = []
    for line in listing.decode("utf8", "replace").splitlines():
        if not line.startswith("-"):
            continue
        parts = line.split(None, 7)
        if len(parts) != 8 or not parts[4].isdigit():
            raise HTTPException(422, "无法解析 HDFS 文件清单")
        name = parts[7]
        relative = urlsplit(name).path
        parent = urlsplit(location).path.rstrip("/")
        if relative != parent and not relative.startswith(parent + "/"):
            raise HTTPException(422, "文件清单超出请求目录")
        if any(p.startswith(("_", ".")) for p in relative[len(parent) :].split("/")):
            continue
        kind = name.lower().rsplit(".", 1)[-1]
        if kind not in ("parquet", "csv") or fmt not in ("auto", kind):
            continue
        # Rebuild from the approved root, never trust an authority from ls.
        selected.append((resolve_hdfs(relative), kind, int(parts[4])))
    if not selected:
        raise HTTPException(422, "未找到匹配的 .csv 或 .parquet 文件")
    if len(selected) > MAX_FILES or sum(size for _, _, size in selected) > LIMIT:
        raise HTTPException(413, "目录最多 32 个数据文件，合计最多 8 MiB")
    if len({kind for _, kind, _ in selected}) != 1:
        raise HTTPException(422, "目录包含多种格式，请指定 CSV 或 Parquet")
    remaining = LIMIT
    for name, kind, size in sorted(selected):
        data = dfs(["-cat", name], min(remaining, CSV_LIMIT if kind == "csv" else LIMIT), deadline)
        if size != len(data):
            raise HTTPException(409, "文件大小已变化，请重新预览")
        remaining -= len(data)
        yield name, kind, data


def files(req, store, bucket):
    if req.source == "hdfs":
        yield from hdfs_files(req.path, req.format)
        return
    if req.source == "s3":
        if not bucket:
            raise HTTPException(409, "尚未配置对象存储")
        if not safe_path(req.path) or req.path.startswith("/") or ".." in req.path:
            raise HTTPException(422, "请填写 imports/ 下的相对文件路径")
        kind = req.path.lower().rsplit(".", 1)[-1]
        if kind not in ("csv", "parquet") or req.format not in ("auto", kind):
            raise HTTPException(422, "请选择与文件扩展名一致的格式")
        try:
            body = store.get_object(Bucket=bucket, Key="imports/" + req.path)["Body"]
            try:
                raw = body.read(LIMIT + 1)
            finally:
                body.close()
        except Exception as error:
            raise HTTPException(422, "无法读取当前桶 imports/ 下的文件") from error
        yield req.path, kind, raw
        return
    if req.source == "parquet":
        try:
            raw = base64.b64decode(req.content, validate=True)
        except ValueError as error:
            raise HTTPException(422, "Parquet 文件编码无效") from error
        yield "upload.parquet", "parquet", raw
    else:
        yield "upload.csv", "csv", req.content.encode()


def records(raw, kind):
    if len(raw) > LIMIT or (kind == "csv" and len(raw) > CSV_LIMIT):
        raise HTTPException(413, "单个 CSV 最大 512 KiB，Parquet 最大 8 MiB")
    if kind == "csv":
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        names = next(reader, [])
        if names not in (COLUMNS, COLUMNS + ["split"]):
            raise HTTPException(422, "表头应为 user,item,label 或 user,item,label,split")
        return names, ["int"] * 3 + (["string"] if len(names) == 4 else []), reader

    import pyarrow as pa
    import pyarrow.parquet as pq

    try:
        pf = pq.ParquetFile(
            pa.BufferReader(raw), thrift_string_size_limit=LIMIT, thrift_container_size_limit=65536
        )
        schema = pf.schema_arrow
        names = COLUMNS + (["split"] if "split" in schema.names else [])
        if any(schema.names.count(k) != 1 for k in names):
            raise HTTPException(422, "Parquet 必须包含唯一的 user、item、label 列，可选 split")
        if (
            pf.metadata.num_rows > 4096
            or sum(pf.metadata.row_group(i).total_byte_size for i in range(pf.num_row_groups))
            > 32 * 1024 * 1024
        ):
            raise HTTPException(413, "Parquet 超过 4096 行或解压后超过 32 MiB")
        types = [schema.field(k).type for k in names]
        if not all(pa.types.is_integer(t) for t in types[:2]) or not (
            pa.types.is_integer(types[2]) or pa.types.is_boolean(types[2]) or pa.types.is_floating(types[2])
        ):
            raise HTTPException(422, "Parquet 用户和物品须为整数，标签须为数值或布尔值")
        if len(types) == 4 and not (pa.types.is_string(types[3]) or pa.types.is_large_string(types[3])):
            raise HTTPException(422, "split 须为字符串")
        table = pf.read(columns=names, use_threads=False)
        return names, list(map(str, types)), zip(*(table[k].to_pylist() for k in names))
    except (pa.ArrowException, OSError, ValueError, OverflowError) as error:
        raise HTTPException(422, "无法解析 Parquet，请检查文件和列类型") from error


def prepare(req, store, bucket):
    groups = {"train": [], "validation": []}
    seen = set()
    schema = None
    paths = []
    for path, kind, raw in files(req, store, bucket):
        paths.append(path)
        try:
            names, types, rows = records(raw, kind)
            current = dict(zip(names, types))
            if schema and current != schema:
                raise HTTPException(422, "目录内各文件的列和类型必须一致")
            schema = current
            for i, row in enumerate(rows, 2 if kind == "csv" else 1):
                if not row:
                    continue
                if len(row) != len(names):
                    raise HTTPException(422, f"第 {i} 行字段数错误")
                if kind == "parquet" and row[2] not in (0, 1):
                    raise HTTPException(422, f"第 {i} 行标签必须是 0 或 1")
                user, item, label = map(int, row[:3])
                split = (
                    row[3].strip()
                    if len(row) == 4 and isinstance(row[3], str)
                    else ("train" if len(row) == 3 else None)
                )
                if not (0 <= user < 64 and 0 <= item < 64 and label in (0, 1) and split in groups):
                    raise HTTPException(422, f"第 {i} 行 ID、标签或分组不合法")
                if (user, item) in seen:
                    raise HTTPException(422, f"第 {i} 行用户与物品组合重复")
                seen.add((user, item))
                groups[split].append([user, item, label])
        except HTTPException as error:
            raise HTTPException(error.status_code, f"{path.rsplit('/', 1)[-1]} · {error.detail}") from error
        except (UnicodeError, csv.Error, ValueError, TypeError, OverflowError) as error:
            raise HTTPException(
                422, f"{path.rsplit('/', 1)[-1]} · 请检查 UTF-8 编码、空值和整数列"
            ) from error
    if "split" not in schema:
        cut = max(1, len(seen) // 5)
        groups["validation"] = groups["train"][-cut:]
        del groups["train"][-cut:]
    if not all(groups.values()):
        raise HTTPException(422, "训练集和验证集都必须有样本")
    return groups, dict(
        format=kind,
        columns=schema,
        files=len(paths),
        path=resolve_hdfs(req.path) if req.source == "hdfs" else req.path,
    )
