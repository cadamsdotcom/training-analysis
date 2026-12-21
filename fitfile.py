"""Minimal FIT decoder (stdlib only): enough for session summaries and per-second records.

Handles normal and compressed-timestamp headers, both byte orders, developer fields (skipped) and
gzip/zip wrappers (Garmin's download-service returns a zip). Field numbers follow the FIT SDK profile:
  session (msg 18): 7 total_elapsed_time, 9 total_distance, 16 avg_heart_rate, 20 avg_power,
                    24 total_training_effect, 137 total_anaerobic_training_effect,
                    168 training_load_peak (Garmin training load, value / 65536)
  record  (msg 20): 253 timestamp, 3 heart_rate, 7 power, 5 distance (cm), 6 speed (mm/s), 73 enhanced_speed
"""
import gzip
import io
import struct
import zipfile

FMT = {0: "B", 1: "b", 2: "B", 10: "B", 13: "B", 131: "h", 132: "H", 133: "i", 134: "I", 136: "f",
       137: "d", 139: "H", 140: "I", 142: "q", 143: "Q", 144: "Q"}
INVALID = {"B": 0xFF, "b": 0x7F, "H": 0xFFFF, "h": 0x7FFF, "I": 0xFFFFFFFF, "i": 0x7FFFFFFF}
FIT_EPOCH = 631065600  # 1989-12-31T00:00:00Z


def unwrap(raw):
    if raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".fit"))
            return z.read(name)
    return raw


def messages(raw):
    """Yield (global_message_number, {field_number: value}) for every data message."""
    raw = unwrap(raw)
    hsize = raw[0]
    end = hsize + struct.unpack("<I", raw[4:8])[0]
    pos, defs, last_ts = hsize, {}, None
    while pos < end:
        h = raw[pos]
        pos += 1
        if h & 0x80:  # compressed timestamp
            local, offset = (h >> 5) & 0x3, h & 0x1F
            if last_ts is not None:
                ts = (last_ts & ~0x1F) + offset
                if offset < (last_ts & 0x1F):
                    ts += 0x20
                last_ts = ts
        elif h & 0x40:  # definition message
            local, dev = h & 0xF, h & 0x20
            endian = ">" if raw[pos + 1] else "<"
            gmsg = struct.unpack(endian + "H", raw[pos + 2:pos + 4])[0]
            n = raw[pos + 4]
            pos += 5
            fields = [tuple(raw[pos + 3 * i:pos + 3 * i + 3]) for i in range(n)]
            pos += 3 * n
            dsize = 0
            if dev:
                nd = raw[pos]
                pos += 1
                dsize = sum(raw[pos + 3 * i + 1] for i in range(nd))
                pos += 3 * nd
            defs[local] = (gmsg, endian, fields, dsize)
            continue
        else:
            local = h & 0xF
        gmsg, endian, fields, dsize = defs[local]
        rec = {}
        for num, size, btype in fields:
            b = raw[pos:pos + size]
            pos += size
            fmt = FMT.get(btype & 0x9F if btype & 0x80 else btype)
            if fmt and size == struct.calcsize(fmt):
                v = struct.unpack(endian + fmt, b)[0]
                if INVALID.get(fmt) != v:
                    rec[num] = v
        pos += dsize
        if h & 0x80 and last_ts is not None:
            rec.setdefault(253, last_ts)
        elif 253 in rec:
            last_ts = rec[253]
        yield gmsg, rec


def summary(raw):
    """Session totals plus per-second streams, in the shapes load.py uses."""
    sess, recs = None, []
    for g, r in messages(raw):
        if g == 18 and sess is None:
            sess = r
        elif g == 20 and 253 in r:
            recs.append(r)
    if sess is None:
        return None
    t0 = recs[0][253] if recs else None
    return {
        "load": sess[168] / 65536 if 168 in sess else None,
        "aero_te": sess[24] / 10 if 24 in sess else None,
        "anaero_te": sess[137] / 10 if 137 in sess else None,
        "elapsed_s": sess.get(7, 0) / 1000,
        "dist_m": sess.get(9, 0) / 100,
        "avg_hr": sess.get(16),
        "avg_power": sess.get(20),
        "start_unix": (recs[0][253] + FIT_EPOCH) if recs else None,
        "stream": {
            "t": [r[253] - t0 for r in recs],
            "hr": [r.get(3) for r in recs],
            "power": [r.get(7) for r in recs],
            "dist_m": [r[5] / 100 if 5 in r else None for r in recs],
        },
    }


def laps(raw):
    """[(distance_m, seconds)] for each lap (FIT lap message 19: 9 total_distance cm, 7 total_elapsed_time ms).
    Pool swims record one lap per interval / rest, so a CSS test's 400 and 200 show up as laps."""
    out = []
    for g, r in messages(raw):
        if g == 19:
            out.append((round(r.get(9, 0) / 100, 1), round(r.get(7, 0) / 1000, 1)))
    return out
