"""Pure-Python decoder for CCSDS 121.0 (Rice/AEC) adaptive entropy coding.

This is an original implementation written from the openly published CCSDS
121.0-B recommended standard ("Lossless Data Compression", Blue Book), as used
by GRIB2 data representation template 5.42. It exists so ICON-D2-RUC fields can
be decoded inside the Home Assistant container, where the compiled libaec
library cannot be installed (Alpine/musl, no compiler).

Scope: decoding only, unsigned samples, with or without the unit-delay
preprocessor — exactly the profile DWD's GRIB2 encoder (libaec via eccodes)
emits. Correctness is established by differential testing against libaec
(bit-exact equality on full real fields and randomized encode/decode
round-trips); structural stream checks raise CcsdsError instead of ever
returning silently wrong data.

Only numpy is required (bundled with Home Assistant).
"""
from __future__ import annotations

import numpy as np

__all__ = ["CcsdsError", "decode"]

_ROS = 5  # "remainder of segment" marker in the zero-block run length code
UNMAP_FALLBACKS = 0  # testing aid: how often the exact unmap fallback ran
_SEGMENT_BLOCKS = 64  # zero-block runs are bounded by 64-block segments

# Descending powers of two used to turn bit slices into integers.
_P64 = (1 << np.arange(63, -1, -1)).astype(np.int64)


class CcsdsError(Exception):
    """Raised when the coded stream is malformed or truncated."""


def _unmap(d: np.ndarray, x0: int, xmax: int) -> np.ndarray:
    """Invert the unit-delay predictor + sign-interleaving for one RSI.

    ``d`` holds the mapped prediction residuals for samples 1..m of the
    reference sample interval, ``x0`` the raw reference sample. Returns the
    reconstructed samples 1..m.

    Mapping (encoder side, theta = min(prev, xmax - prev)):
        delta in [0, theta]      -> d = 2*delta
        delta in [-theta, -1]    -> d = 2*|delta| - 1
        |delta| > theta          -> d = theta + |delta|
    """
    n = d.size
    if n == 0:
        return np.empty(0, dtype=np.int64)

    # Optimistic vectorised path: assume no residual exceeded 2*theta, then
    # verify. ceil(d/2) <= theta  <=>  d <= 2*theta (checked exactly below).
    half = (d >> 1) + (d & 1)
    x = x0 + np.cumsum(np.where(d & 1, -half, half))
    xprev = np.empty(n, dtype=np.int64)
    xprev[0] = x0
    xprev[1:] = x[:-1]
    if bool(np.all(half <= np.minimum(xprev, xmax - xprev))):
        return x  # d <= 2*theta everywhere => every step provably in range

    global UNMAP_FALLBACKS
    UNMAP_FALLBACKS += 1
    # Exact fallback. Zero residuals keep the sample unchanged, so only the
    # nonzero positions need the sequential recurrence; runs of zeros are
    # filled by indexing afterwards. Worst case degrades to a plain loop.
    nz = np.flatnonzero(d)
    xs = np.empty(nz.size + 1, dtype=np.int64)
    xs[0] = xv = x0
    dl = d[nz].tolist()
    for j, dd in enumerate(dl):
        theta = xv if xv <= xmax - xv else xmax - xv
        if dd <= 2 * theta:
            xv += (dd >> 1) if not dd & 1 else -((dd + 1) >> 1)
        elif xv <= xmax - xv:  # theta was the downward room -> overflow is up
            xv += dd - theta
        else:
            xv -= dd - theta
        xs[j + 1] = xv
    return xs[np.cumsum(d != 0)]


def _se_expand(gamma: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Invert the second-extension pairing gamma = m(m+1)/2 + d1, m = d0+d1."""
    g = gamma.astype(np.float64)
    m = ((np.sqrt(8.0 * g + 1.0) - 1.0) / 2.0).astype(np.int64)
    # Exact integer correction of the float sqrt (off by at most one).
    m = np.where((m + 1) * (m + 2) // 2 <= gamma, m + 1, m)
    m = np.where(m * (m + 1) // 2 > gamma, m - 1, m)
    d1 = gamma - m * (m + 1) // 2
    return m - d1, d1


def decode(
    data: bytes,
    nsamples: int,
    nbits: int,
    block_size: int,
    rsi: int,
    preprocess: bool = True,
    _stats: dict | None = None,
) -> np.ndarray:
    """Decode a CCSDS 121.0 payload to ``nsamples`` unsigned integers.

    Parameters mirror GRIB2 template 5.42: sample resolution ``nbits`` (1..32,
    unsigned), ``block_size`` samples per block, ``rsi`` blocks per reference
    sample interval, ``preprocess`` per the CCSDS flags octet (bit 8).
    ``_stats`` (testing aid) counts how often each block mode was taken.
    """

    def _count(key: str) -> None:
        if _stats is not None:
            _stats[key] = _stats.get(key, 0) + 1
    if not 1 <= nbits <= 32:
        raise CcsdsError(f"unsupported sample resolution {nbits}")
    if block_size <= 0 or rsi <= 0:
        raise CcsdsError("invalid block size / RSI")

    bits = np.unpackbits(np.frombuffer(data, dtype=np.uint8))
    nbit_total = bits.size
    ones = np.flatnonzero(bits).astype(np.int64)
    n_ones = ones.size

    id_len = 5 if nbits > 16 else (4 if nbits > 8 else 3)
    uncomp_id = (1 << id_len) - 1
    xmax = (1 << nbits) - 1
    j_blk = block_size
    total_blocks = -(-nsamples // j_blk)

    out = np.empty(nsamples, dtype=np.int64)
    out_done = 0
    pos = 0

    def bits_int(count: int) -> int:
        """Read ``count`` bits (MSB first) as one unsigned integer."""
        nonlocal pos
        if pos + count > nbit_total:
            raise CcsdsError("coded stream exhausted")
        v = int(bits[pos : pos + count] @ _P64[64 - count :])
        pos += count
        return v

    def bits_vec(count: int, width: int) -> np.ndarray:
        """Read ``count`` consecutive ``width``-bit unsigned integers."""
        nonlocal pos
        need = count * width
        if pos + need > nbit_total:
            raise CcsdsError("coded stream exhausted")
        v = bits[pos : pos + need].reshape(count, width) @ _P64[64 - width :]
        pos += need
        return v

    def fs_vec(count: int) -> np.ndarray:
        """Read ``count`` fundamental-sequence codewords (zeros, then a 1)."""
        nonlocal pos
        j = int(np.searchsorted(ones, pos, side="left"))
        if j + count > n_ones:
            raise CcsdsError("coded stream exhausted in FS run")
        sel = ones[j : j + count]
        vals = np.empty(count, dtype=np.int64)
        vals[0] = sel[0] - pos
        if count > 1:
            np.subtract(sel[1:], sel[:-1], out=vals[1:])
            vals[1:] -= 1
        pos = int(sel[-1]) + 1
        return vals

    blocks_done = 0
    while blocks_done < total_blocks:
        blocks_this = min(rsi, total_blocks - blocks_done)
        nsamp_this = blocks_this * j_blk
        # Mapped residuals for this RSI; slot 0 belongs to the reference
        # sample when preprocessing is on. Zero blocks simply leave zeros.
        d = np.zeros(nsamp_this, dtype=np.int64)
        ref_pending = preprocess
        ref_val = 0
        b = 0
        while b < blocks_this:
            ref = ref_pending
            base = b * j_blk
            id_ = bits_int(id_len)

            if id_ == 0:  # low-entropy options
                sub = bits_int(1)
                if ref:
                    ref_val = bits_int(nbits)
                    ref_pending = False
                if sub == 0:  # zero-block run
                    run = fs_vec(1)[0] + 1
                    _count("zero_ros" if run == _ROS else "zero")
                    if ref:
                        _count("zero_ref")
                    if run == _ROS:  # rest of the 64-block segment
                        run = min(
                            blocks_this - b,
                            _SEGMENT_BLOCKS - (b % _SEGMENT_BLOCKS),
                        )
                    elif run > _ROS:
                        run -= 1
                    if run > blocks_this - b:
                        raise CcsdsError("zero-block run exceeds RSI")
                    b += int(run)  # d[] is already zero-filled
                    continue
                # second extension: block_size//2 position-aligned pairs
                _count("se_ref" if ref else "se")
                gamma = fs_vec(j_blk // 2)
                d0, d1 = _se_expand(gamma)
                if np.any(d0 < 0):
                    raise CcsdsError("invalid second-extension codeword")
                pairs = np.empty(j_blk, dtype=np.int64)
                pairs[0::2] = d0
                pairs[1::2] = d1
                # With a reference sample, slot 0 of the first pair is the
                # reference itself; only its partner carries a residual.
                d[base + (1 if ref else 0) : base + j_blk] = pairs[
                    (1 if ref else 0) :
                ]
                b += 1
                continue

            if id_ == uncomp_id:  # uncompressed: raw nbits per sample
                _count("uncomp_ref" if ref else "uncomp")
                vals = bits_vec(j_blk, nbits)
                if ref:
                    ref_val = int(vals[0])
                    ref_pending = False
                    d[base + 1 : base + j_blk] = vals[1:]
                else:
                    d[base : base + j_blk] = vals
                b += 1
                continue

            # Sample splitting with k = id - 1 (k = 0 is the plain FS option):
            # reference sample first, then all FS parts, then all k-bit LSBs.
            k = id_ - 1
            _count(f"split_k{k}_ref" if ref else f"split_k{k}")
            if ref:
                ref_val = bits_int(nbits)
                ref_pending = False
            cnt = j_blk - (1 if ref else 0)
            vals = fs_vec(cnt)
            if k:
                vals = (vals << k) | bits_vec(cnt, k)
            d[base + (1 if ref else 0) : base + j_blk] = vals
            b += 1

        # Reconstruct this RSI and append what is still needed.
        if preprocess:
            if ref_pending:
                raise CcsdsError("RSI produced no reference sample")
            x = _unmap(d[1:], ref_val, xmax)
            take = min(nsamp_this, nsamples - out_done)
            out[out_done] = ref_val
            if take > 1:
                out[out_done + 1 : out_done + take] = x[: take - 1]
        else:
            take = min(nsamp_this, nsamples - out_done)
            out[out_done : out_done + take] = d[:take]
        out_done += take
        blocks_done += blocks_this

    if out_done != nsamples:
        raise CcsdsError("decoded sample count mismatch")
    if np.any(out < 0) or np.any(out > xmax):
        raise CcsdsError("decoded sample out of range")
    return out
