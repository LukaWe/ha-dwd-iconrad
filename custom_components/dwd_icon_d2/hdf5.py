"""Minimal pure-Python HDF5 reader for DWD's ODIM_H5 radar composites.

An original implementation written from the openly published HDF5 File Format
Specification. It exists so the RV radar nowcast (shipped as ODIM_H5 since DWD
retired the RADOLAN binary) can be read inside the Home Assistant container
without h5py and the native HDF5 library.

Scope: reading only, and only the classic file layout DWD's composites use —
superblock v0/v1, version-1 object headers, symbol-table groups, compact
attributes (fixed-length strings and numeric values), and compact, contiguous
or chunked (version-1 B-tree) datasets with the deflate and shuffle filters.
Anything else raises Hdf5Error instead of ever returning silently wrong data.
Correctness is established by differential testing against h5py (byte-equal
grids and attribute values on real DWD files).

Standard library only.
"""
from __future__ import annotations

import itertools
import math
import struct
import zlib
from dataclasses import dataclass
from typing import Any

__all__ = ["Dataset", "H5File", "Hdf5Error"]

_SIGNATURE = b"\x89HDF\r\n\x1a\n"

# Object header message types
_MSG_DATASPACE = 0x0001
_MSG_DATATYPE = 0x0003
_MSG_LAYOUT = 0x0008
_MSG_FILTERS = 0x000B
_MSG_ATTRIBUTE = 0x000C
_MSG_CONTINUATION = 0x0010
_MSG_SYMBOL_TABLE = 0x0011

_FILTER_DEFLATE = 1
_FILTER_SHUFFLE = 2

# numpy-style dtype kind + size -> struct format character
_STRUCT = {
    "u1": "B", "u2": "H", "u4": "I", "u8": "Q",
    "i1": "b", "i2": "h", "i4": "i", "i8": "q",
    "f4": "f", "f8": "d",
}


class Hdf5Error(Exception):
    """Raised when the file is malformed or uses an unsupported feature."""


@dataclass
class Dataset:
    """A fully read dataset: C-order sample bytes plus shape and dtype."""

    shape: tuple[int, ...]
    dtype: str  # numpy-style, e.g. "<u4"
    data: bytes

    def item(self, *index: int) -> int | float:
        """Return one sample by its (row, col, ...) index."""
        flat = 0
        for i, n in zip(index, self.shape, strict=True):
            flat = flat * n + i
        size = int(self.dtype[2:])
        return struct.unpack_from(_struct_fmt(self.dtype), self.data, flat * size)[0]


def _struct_fmt(dtype: str) -> str:
    try:
        return dtype[0] + _STRUCT[dtype[1:]]
    except KeyError:
        raise Hdf5Error(f"unsupported numeric type {dtype}") from None


class H5File:
    """An HDF5 file held in memory; objects are addressed by '/'-paths."""

    def __init__(self, data: bytes) -> None:
        if data[:8] != _SIGNATURE:
            raise Hdf5Error("not an HDF5 file")
        version = data[8]
        if version not in (0, 1):
            raise Hdf5Error(f"unsupported superblock version {version}")
        self._buf = data
        self._osize = data[13]  # size of file addresses
        self._lsize = data[14]  # size of lengths
        if self._osize != 8 or self._lsize != 8:
            raise Hdf5Error("unsupported address/length size")
        # Base, free-space, end-of-file and driver addresses precede the root
        # group's symbol table entry (v1 inserts 4 bytes of B-tree K first).
        root_entry = (24 if version == 0 else 28) + 4 * self._osize
        self._root = self._addr(root_entry + self._osize)

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def attrs(self, path: str) -> dict[str, Any]:
        """Attributes of the group or dataset at ``path``."""
        out: dict[str, Any] = {}
        for mtype, pos in self._messages(self._lookup(path)):
            if mtype == _MSG_ATTRIBUTE:
                name, value = self._attribute(pos)
                out[name] = value
        return out

    def dataset(self, path: str) -> Dataset:
        """Read the numeric dataset at ``path`` in full."""
        shape = dtype = layout = None
        filters: list[int] = []
        for mtype, pos in self._messages(self._lookup(path)):
            if mtype == _MSG_DATASPACE:
                shape = self._dataspace(pos)
            elif mtype == _MSG_DATATYPE:
                dtype = self._datatype(pos)
            elif mtype == _MSG_LAYOUT:
                layout = pos
            elif mtype == _MSG_FILTERS:
                filters = self._filters(pos)
        if shape is None or dtype is None or layout is None:
            raise Hdf5Error(f"{path!r} is not a dataset")
        _struct_fmt(dtype)  # numeric types only
        itemsize = int(dtype[2:])
        nbytes = math.prod(shape) * itemsize

        buf = self._buf
        version, cls = buf[layout], buf[layout + 1]
        if version != 3:
            raise Hdf5Error(f"unsupported data layout version {version}")
        if cls == 0:  # compact: the samples live in the message itself
            (size,) = struct.unpack_from("<H", buf, layout + 2)
            data = buf[layout + 4 : layout + 4 + size]
        elif cls == 1:  # contiguous
            addr = self._addr(layout + 2)
            data = buf[addr : addr + nbytes]
        elif cls == 2:  # chunked
            ndims = buf[layout + 2]  # rank + 1 (last = element size)
            btree = self._addr(layout + 3)
            chunk = struct.unpack_from(f"<{ndims}I", buf, layout + 3 + self._osize)
            data = self._read_chunked(btree, shape, chunk[:-1], itemsize, filters)
        else:
            raise Hdf5Error(f"unsupported data layout class {cls}")
        if len(data) != nbytes:
            raise Hdf5Error(f"{path!r}: {len(data)} bytes, expected {nbytes}")
        return Dataset(shape, dtype, bytes(data))

    # ------------------------------------------------------------------ #
    # Object headers and groups
    # ------------------------------------------------------------------ #
    def _addr(self, pos: int) -> int:
        return struct.unpack_from("<Q", self._buf, pos)[0]

    def _messages(self, addr: int) -> list[tuple[int, int]]:
        """(type, data position) of every message in a v1 object header."""
        buf = self._buf
        if buf[addr] != 1:
            raise Hdf5Error(f"unsupported object header version {buf[addr]}")
        (count,) = struct.unpack_from("<H", buf, addr + 2)
        (size,) = struct.unpack_from("<I", buf, addr + 8)
        blocks = [(addr + 16, size)]  # 12-byte prefix padded to 8-byte alignment
        out: list[tuple[int, int]] = []
        while blocks and len(out) < count:
            pos, length = blocks.pop(0)
            end = pos + length
            while pos + 8 <= end and len(out) < count:
                mtype, msize, mflags = struct.unpack_from("<HHB", buf, pos)
                if mflags & 0x02:
                    raise Hdf5Error("shared header messages are unsupported")
                data = pos + 8
                if mtype == _MSG_CONTINUATION:
                    blocks.append((self._addr(data), self._addr(data + self._osize)))
                out.append((mtype, data))
                pos = data + msize
        return out

    def _lookup(self, path: str) -> int:
        """Object header address of ``path``, walking from the root group."""
        addr = self._root
        for name in filter(None, path.split("/")):
            children = self._children(addr)
            if name not in children:
                raise Hdf5Error(f"no object {path!r}")
            addr = children[name]
        return addr

    def _children(self, addr: int) -> dict[str, int]:
        """Name -> object header address for every member of a group."""
        for mtype, pos in self._messages(addr):
            if mtype == _MSG_SYMBOL_TABLE:
                btree = self._addr(pos)
                heap = self._addr(pos + self._osize)
                break
        else:
            raise Hdf5Error("not a symbol-table group")
        buf = self._buf
        if buf[heap : heap + 4] != b"HEAP":
            raise Hdf5Error("bad local heap signature")
        names = self._addr(heap + 8 + 2 * self._lsize)  # heap data segment

        out: dict[str, int] = {}
        entry_size = 2 * self._osize + 24
        for _, snod in self._btree_leaves(btree, 0, self._lsize):
            if buf[snod : snod + 4] != b"SNOD":
                raise Hdf5Error("bad symbol table node signature")
            (nsyms,) = struct.unpack_from("<H", buf, snod + 6)
            for i in range(nsyms):
                entry = snod + 8 + i * entry_size
                start = names + self._addr(entry)
                name = buf[start : buf.index(b"\0", start)].decode("utf-8")
                out[name] = self._addr(entry + self._osize)
        return out

    def _btree_leaves(
        self, addr: int, node_type: int, key_size: int
    ) -> list[tuple[int, int]]:
        """(key position, child address) of every leaf entry of a v1 B-tree."""
        buf = self._buf
        if buf[addr : addr + 4] != b"TREE" or buf[addr + 4] != node_type:
            raise Hdf5Error("bad B-tree node")
        level = buf[addr + 5]
        (used,) = struct.unpack_from("<H", buf, addr + 6)
        pos = addr + 8 + 2 * self._osize  # past both sibling addresses
        out: list[tuple[int, int]] = []
        for _ in range(used):
            child = self._addr(pos + key_size)
            if level:
                out.extend(self._btree_leaves(child, node_type, key_size))
            else:
                out.append((pos, child))
            pos += key_size + self._osize
        return out

    # ------------------------------------------------------------------ #
    # Messages
    # ------------------------------------------------------------------ #
    def _dataspace(self, pos: int) -> tuple[int, ...]:
        buf = self._buf
        version, rank = buf[pos], buf[pos + 1]
        if version == 1:
            dims = pos + 8
        elif version == 2:
            if buf[pos + 3] == 2:  # null dataspace
                return (0,)
            dims = pos + 4
        else:
            raise Hdf5Error(f"unsupported dataspace version {version}")
        return struct.unpack_from(f"<{rank}Q", buf, dims)

    def _datatype(self, pos: int) -> str:
        """numpy-style type string; fixed-length strings come back as 'S<n>'."""
        buf = self._buf
        cls = buf[pos] & 0x0F
        bits = buf[pos + 1]
        (size,) = struct.unpack_from("<I", buf, pos + 4)
        if cls == 0:  # fixed-point
            order = ">" if bits & 0x01 else "<"
            return f"{order}{'i' if bits & 0x08 else 'u'}{size}"
        if cls == 1:  # floating-point (bit 6 would mean VAX order)
            if bits & 0x40:
                raise Hdf5Error("VAX floating-point is unsupported")
            return f"{'>' if bits & 0x01 else '<'}f{size}"
        if cls == 3:
            return f"S{size}"
        raise Hdf5Error(f"unsupported datatype class {cls}")

    def _attribute(self, pos: int) -> tuple[str, Any]:
        buf = self._buf
        version = buf[pos]
        if version not in (1, 2, 3):
            raise Hdf5Error(f"unsupported attribute version {version}")
        name_size, type_size, space_size = struct.unpack_from("<HHH", buf, pos + 2)
        # v1 pads every part to 8 bytes; v3 adds a name-encoding byte.
        pad = (lambda n: (n + 7) & ~7) if version == 1 else (lambda n: n)
        p = pos + (9 if version == 3 else 8)
        name = buf[p : p + name_size].split(b"\0", 1)[0].decode("utf-8")
        p += pad(name_size)
        dtype = self._datatype(p)
        p += pad(type_size)
        shape = self._dataspace(p)
        p += pad(space_size)

        count = math.prod(shape)
        if dtype[0] == "S":
            size = int(dtype[1:])
            values: list[Any] = [
                buf[p + i * size : p + (i + 1) * size]
                .split(b"\0", 1)[0]
                .rstrip(b" ")
                .decode("utf-8", "replace")
                for i in range(count)
            ]
        else:
            values = list(struct.unpack_from(
                dtype[0] + _struct_fmt(dtype)[1] * count, buf, p
            ))
        return name, values[0] if shape == () else values

    def _filters(self, pos: int) -> list[int]:
        """Filter ids of a pipeline message, in the order they were applied."""
        buf = self._buf
        version, count = buf[pos], buf[pos + 1]
        if version not in (1, 2):
            raise Hdf5Error(f"unsupported filter pipeline version {version}")
        p = pos + (8 if version == 1 else 2)
        ids: list[int] = []
        for _ in range(count):
            (fid,) = struct.unpack_from("<H", buf, p)
            if version == 1 or fid >= 256:
                name_len, _flags, nvalues = struct.unpack_from("<HHH", buf, p + 2)
                p += 8
            else:  # v2 omits the name length for predefined filters
                name_len = 0
                _flags, nvalues = struct.unpack_from("<HH", buf, p + 2)
                p += 6
            p += (name_len + 7) & ~7 if version == 1 else name_len
            p += 4 * nvalues
            if version == 1 and nvalues % 2:
                p += 4
            ids.append(fid)
        return ids

    # ------------------------------------------------------------------ #
    # Chunked storage
    # ------------------------------------------------------------------ #
    def _read_chunked(
        self,
        btree: int,
        shape: tuple[int, ...],
        chunk: tuple[int, ...],
        itemsize: int,
        filters: list[int],
    ) -> bytearray:
        rank = len(shape)
        # Unwritten chunks would read as the fill value, which isn't parsed
        # here — so every chunk must be present.
        expected = math.prod(-(-s // c) for s, c in zip(shape, chunk))
        if btree == 0xFFFFFFFFFFFFFFFF:
            raise Hdf5Error("dataset has no stored chunks")
        leaves = self._btree_leaves(btree, 1, 8 + 8 * (rank + 1))
        if len(leaves) != expected:
            raise Hdf5Error(f"{len(leaves)} of {expected} chunks stored")
        out = bytearray(math.prod(shape) * itemsize)
        chunk_bytes = math.prod(chunk) * itemsize
        buf = self._buf
        for key, addr in leaves:
            size, mask = struct.unpack_from("<II", buf, key)
            offsets = struct.unpack_from(f"<{rank}Q", buf, key + 8)
            data = _unfilter(buf[addr : addr + size], filters, mask, itemsize)
            if len(data) != chunk_bytes:
                raise Hdf5Error("chunk size mismatch after filtering")
            # Copy the chunk row by row (along the last axis), clipped to the
            # dataset edge — edge chunks are stored at full chunk size.
            run = min(chunk[-1], shape[-1] - offsets[-1]) * itemsize
            lead = [
                range(min(c, s - o))
                for c, s, o in zip(chunk[:-1], shape[:-1], offsets[:-1])
            ]
            for idx in itertools.product(*lead):
                src = dst = 0
                for axis, i in enumerate(idx):
                    src = src * chunk[axis] + i
                    dst = dst * shape[axis] + offsets[axis] + i
                src = src * chunk[-1] * itemsize
                dst = (dst * shape[-1] + offsets[-1]) * itemsize
                out[dst : dst + run] = data[src : src + run]
        return out


def _unfilter(data: bytes, filters: list[int], mask: int, itemsize: int) -> bytes:
    """Undo a chunk's filter pipeline (skipping filters its mask disabled)."""
    for i in reversed(range(len(filters))):
        if mask & (1 << i):
            continue
        if filters[i] == _FILTER_DEFLATE:
            try:
                data = zlib.decompress(data)
            except zlib.error as err:
                raise Hdf5Error(f"deflate failed: {err}") from err
        elif filters[i] == _FILTER_SHUFFLE:
            n = len(data) // itemsize
            out = bytearray(data)  # a trailing partial element stays as-is
            for b in range(itemsize):
                out[b : n * itemsize : itemsize] = data[b * n : (b + 1) * n]
            data = bytes(out)
        else:
            raise Hdf5Error(f"unsupported filter {filters[i]}")
    return data
