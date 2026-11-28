#!/usr/bin/env python3
"""Cuts the detailed offline map packs out of open PMTiles archives (owner 2026-11-28).

    build_map_pack.py sizes   <source> --maxzoom 9 [--bbox W,S,E,N]     bytes per zoom, nothing downloaded but directories
    build_map_pack.py extract <source> <out.pmtiles> --minzoom 0 --maxzoom 7 [--bbox W,S,E,N]
    build_map_pack.py stats   <file.pmtiles> [--zoom 7]                 layers and kinds of a vector archive
    build_map_pack.py info    <file.pmtiles>                            header, bytes, SHA-256

<source> is a local file or an https address read with range requests (the Protomaps daily build, OpenStreetMap
data under the ODbL; the Mapterhorn terrain archive). Python standard library only; nothing is executed from the
network. The output is a plain PMTiles v3 archive with gzip directories – the format `OFPeta/PMTiles.swift` reads."""
import argparse, gzip, hashlib, json, math, os, struct, sys, tempfile, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

HEADER = 127


class Source:
    def __init__(self, where):
        self.where, self.remote = where, where.startswith("http")
        self.file = None if self.remote else open(where, "rb")

    def read(self, offset, length):
        if not self.remote:
            self.file.seek(offset)
            return self.file.read(length)
        for attempt in range(6):
            try:
                req = urllib.request.Request(self.where, headers={"Range": f"bytes={offset}-{offset + length - 1}",
                                                                  "User-Agent": "pilotapppro-map-pack/1"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = r.read()
                if len(data) == length:
                    return data
            except Exception as error:  # noqa: BLE001 – retried, then reported
                last = error
            time.sleep(2 + 3 * attempt)
        sys.exit(f"could not read {length} bytes at {offset}: {last if 'last' in dir() else 'short answer'}")


def header(raw):
    if raw[:7] != b"PMTiles" or raw[7] != 3:
        sys.exit("not a PMTiles v3 archive")
    f = struct.unpack_from("<11Q", raw, 8)
    names = ["root_off", "root_len", "meta_off", "meta_len", "leaf_off", "leaf_len", "data_off", "data_len",
             "addressed", "entries", "contents"]
    h = dict(zip(names, f))
    h["clustered"], h["internal"], h["tile_comp"], h["tile_type"], h["minzoom"], h["maxzoom"] = raw[96:102]
    h["bounds"] = struct.unpack_from("<4i", raw, 102)
    return h


def varints(data):
    out, value, shift = [], 0, 0
    for byte in data:
        value |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
        else:
            out.append(value)
            value, shift = 0, 0
    return out


def directory(raw, compression):
    if compression == 2:
        raw = gzip.decompress(raw)
    v = varints(raw)
    n = v[0]
    ids, runs, lengths, offsets = [], v[1 + n:1 + 2 * n], v[1 + 2 * n:1 + 3 * n], []
    tile = 0
    for d in v[1:1 + n]:
        tile += d
        ids.append(tile)
    for i, stored in enumerate(v[1 + 3 * n:1 + 4 * n]):
        offsets.append(offsets[-1] + lengths[i - 1] if stored == 0 and i > 0 else max(stored - 1, 0))
    return list(zip(ids, runs, lengths, offsets))


def tile_id(z, x, y):
    if z == 0:
        return 0
    before = sum(4 ** i for i in range(z))
    d, s = 0, 1 << (z - 1)
    while s > 0:
        rx, ry = (1 if x & s else 0), (1 if y & s else 0)
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x, y = (s - 1 - x) & (s - 1), (s - 1 - y) & (s - 1)
            x, y = y, x
        s //= 2
    return before + d


def lonlat_tile(lon, lat, z):
    n = 1 << z
    x = int((lon + 180) / 360 * n)
    s = math.sin(math.radians(max(min(lat, 85.0511), -85.0511)))
    y = int((0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


class Archive:
    def __init__(self, where):
        self.src = Source(where)
        self.h = header(self.src.read(0, HEADER))
        self.root = directory(self.src.read(self.h["root_off"], self.h["root_len"]), self.h["internal"])
        self.leaves = {}

    def find(self, tile):
        entries = self.root
        for _ in range(4):
            lo, hi = 0, len(entries) - 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if entries[mid][0] <= tile:
                    lo = mid + 1
                else:
                    hi = mid - 1
            if hi < 0:
                return None
            start, run, length, offset = entries[hi]
            if run > 0:
                return (offset, length) if tile - start < run else None
            if offset not in self.leaves:
                self.leaves[offset] = directory(self.src.read(self.h["leaf_off"] + offset, length), self.h["internal"])
            entries = self.leaves[offset]
        return None


# ---- Slimming vector tiles: only the layers, features and properties the app draws -------------------------------

WATER = {"ocean", "water", "lake", "river", "stream", "canal", "riverbank", "basin", "reservoir", "dock", "playa"}
LANDUSE = {"aerodrome", "runway", "apron", "residential", "industrial", "commercial", "military", "glacier"}
ROADS = {"highway", "major_road", "rail", "ferry", "aeroway"}
KEYS = {"kind", "kind_detail", "name", "name:en", "population_rank", "min_zoom", "capital"}


def keep_feature(layer, kind, detail, shape):
    if layer == "earth":
        return kind == "earth" and shape == 3
    if layer == "water":
        return kind in WATER and shape != 1
    if layer == "landcover":
        return True
    if layer == "landuse":
        return kind in LANDUSE
    if layer == "roads":
        return kind in ROADS or (kind == "minor_road" and detail != "service")
    if layer == "places":
        return kind == "locality"
    return False


def put_varint(v, out):
    while v > 0x7F:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)


def put_bytes(number, payload, out):
    put_varint(number << 3 | 2, out)
    put_varint(len(payload), out)
    out += payload


def slim_layer(layer):
    fields = proto(layer)
    name = next(v for k, _, v in fields if k == 1).decode()
    if name not in ("earth", "water", "landcover", "landuse", "roads", "places"):
        return b""
    keys = [v.decode() for k, _, v in fields if k == 3]
    values = [v for k, _, v in fields if k == 4]
    text = {}

    def string(index):
        if index not in text:
            inner = proto(values[index])
            text[index] = inner[0][2].decode() if inner and inner[0][0] == 1 else None
        return text[index]

    new_keys, new_values, key_at, value_at, features = [], [], {}, {}, []
    for k, _, feature in fields:
        if k != 2:
            continue
        tags, shape, geometry = [], 0, b""
        for number, _, v in proto(feature):
            if number == 2:
                tags = varints(v)
            elif number == 3:
                shape = v
            elif number == 4:
                geometry = v
        props = {keys[tags[i]]: tags[i + 1] for i in range(0, len(tags) - 1, 2)}
        kind = string(props["kind"]) if "kind" in props else None
        detail = string(props["kind_detail"]) if "kind_detail" in props else None
        if not keep_feature(name, kind, detail, shape):
            continue
        packed = bytearray()
        for key, value in props.items():
            if key not in KEYS:
                continue
            if key not in key_at:
                key_at[key] = len(new_keys)
                new_keys.append(key)
            if value not in value_at:
                value_at[value] = len(new_values)
                new_values.append(values[value])
            put_varint(key_at[key], packed)
            put_varint(value_at[value], packed)
        out = bytearray()
        put_bytes(2, packed, out)
        put_varint(3 << 3, out)
        put_varint(shape, out)
        put_bytes(4, geometry, out)
        features.append(bytes(out))
    if not features:
        return b""
    out = bytearray()
    put_varint(15 << 3, out)
    put_varint(2, out)
    put_bytes(1, name.encode(), out)
    for feature in features:
        put_bytes(2, feature, out)
    for key in new_keys:
        put_bytes(3, key.encode(), out)
    for value in new_values:
        put_bytes(4, value, out)
    extent = next((v for k, w, v in fields if k == 5 and w == 0), 4096)
    put_varint(5 << 3, out)
    put_varint(extent, out)
    return bytes(out)


def slim_tile(blob):
    """A gzip vector tile with only what the app draws; b"" when nothing is left."""
    out = bytearray()
    for number, wire, layer in proto(gzip.decompress(blob)):
        if number == 3 and wire == 2:
            kept = slim_layer(layer)
            if kept:
                put_bytes(3, kept, out)
    return gzip.compress(bytes(out), 9, mtime=0) if out else b""


def wanted(args, z):
    """Tile coordinates of one zoom: the whole world, or the tiles touching the bounding box."""
    n = 1 << z
    if not args.bbox:
        return [(x, y) for y in range(n) for x in range(n)]
    found = set()
    for box in args.bbox:
        w, s, e, nn = [float(v) for v in box.split(",")]
        x0, y0 = lonlat_tile(w, nn, z)
        x1, y1 = lonlat_tile(e, s, z)
        found.update((x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1))
    return sorted(found)


def plan(archive, args):
    tiles, per_zoom = [], {}
    for z in range(args.minzoom, min(args.maxzoom, archive.h["maxzoom"]) + 1):
        seen = set()
        for x, y in wanted(args, z):
            tile = tile_id(z, x, y)
            hit = archive.find(tile)
            if hit:
                tiles.append((tile, hit))
                seen.add(hit)
        per_zoom[z] = (len(seen), sum(length for _, length in seen))
        print(f"zoom {z:2}: {per_zoom[z][0]:8} different tiles  {per_zoom[z][1] / 1e6:9.1f} MB", flush=True)
    unique = {hit for _, hit in tiles}
    print(f"total: {len(tiles)} tiles, {len(unique)} different, {sum(l for _, l in unique) / 1e6:.1f} MB", flush=True)
    return sorted(tiles)


def groups_of(hits):
    order, groups, current = sorted(hits), [], []
    for offset, length in order:
        if current and (offset - (current[-1][0] + current[-1][1]) > 262144 or offset + length - current[0][0] > 16_000_000):
            groups.append(current)
            current = []
        current.append((offset, length))
    if current:
        groups.append(current)
    return groups


def fetch(archive, hits):
    """Yields {(offset, length): bytes} for merged ranges of the source, in source order."""
    groups = groups_of(hits)

    def one(group):
        start, end = group[0][0], group[-1][0] + group[-1][1]
        blob = archive.src.read(archive.h["data_off"] + start, end - start)
        return {(o, l): blob[o - start:o - start + l] for o, l in group}

    with ThreadPoolExecutor(max_workers=6) as pool:
        for index, part in enumerate(pool.map(one, groups)):
            if index % 25 == 0:
                print(f"  range {index + 1}/{len(groups)}", flush=True)
            yield part


def encode(entries):
    out = bytearray()
    put_varint(len(entries), out)
    last = 0
    for tile, _, _, _ in entries:
        put_varint(tile - last, out)
        last = tile
    for _, run, _, _ in entries:
        put_varint(run, out)
    for _, _, length, _ in entries:
        put_varint(length, out)
    for i, (_, _, length, offset) in enumerate(entries):
        put_varint(0 if i > 0 and offset == entries[i - 1][3] + entries[i - 1][2] else offset + 1, out)
    return gzip.compress(bytes(out), 9, mtime=0)


def build(path, archive, tiles, args, metadata):
    """Reads the tiles, slims them when asked, and writes the archive (tile data through a temporary file)."""
    from multiprocessing import Pool
    placed, by_hash = {}, {}
    size = 0
    scratch = os.path.join(tempfile.gettempdir(), os.path.basename(path) + ".data")
    with open(scratch, "wb") as data, Pool(4) as pool:
        for part in fetch(archive, {hit for _, hit in tiles}):
            hits = list(part)
            blobs = pool.map(slim_tile, [part[h] for h in hits], chunksize=16) if args.slim else [part[h] for h in hits]
            for hit, blob in zip(hits, blobs):
                if not blob:
                    continue
                digest = hashlib.sha1(blob).digest()
                if digest not in by_hash:
                    by_hash[digest] = (size, len(blob))
                    data.write(blob)
                    size += len(blob)
                placed[hit] = by_hash[digest]
    entries = []
    for tile, hit in tiles:
        if hit not in placed:
            continue
        offset, length = placed[hit]
        if entries and entries[-1][3] == offset and entries[-1][0] + entries[-1][1] == tile:
            entries[-1] = (entries[-1][0], entries[-1][1] + 1, length, offset)
        else:
            entries.append((tile, 1, length, offset))
    count = sum(run for _, run, _, _ in entries)
    root, leaves = encode(entries), b""
    if len(root) > 16384 - HEADER:
        per_leaf = 4096
        while True:
            leaves, pointers = bytearray(), []
            for i in range(0, len(entries), per_leaf):
                leaf = encode(entries[i:i + per_leaf])
                pointers.append((entries[i][0], 0, len(leaf), len(leaves)))
                leaves += leaf
            root = encode(pointers)
            if len(root) <= 16384 - HEADER:
                break
            per_leaf *= 2
    meta = gzip.compress(json.dumps(metadata).encode(), 9, mtime=0)
    meta_off = HEADER + len(root)
    leaf_off = meta_off + len(meta)
    data_off = leaf_off + len(leaves)
    h = archive.h
    head = bytearray(b"PMTiles\x03")
    head += struct.pack("<11Q", HEADER, len(root), meta_off, len(meta), leaf_off, len(leaves), data_off, size,
                        count, len(entries), len(by_hash))
    head += bytes([0, 2, h["tile_comp"], h["tile_type"], args.minzoom, min(args.maxzoom, h["maxzoom"])])
    boxes = [[float(v) for v in box.split(",")] for box in args.bbox] if args.bbox else [[-180, -85.051129, 180, 85.051129]]
    bounds = [int(f(b[i] for b in boxes) * 1e7) for i, f in ((0, min), (1, min), (2, max), (3, max))]
    head += struct.pack("<4i", *bounds)
    head += bytes([args.minzoom]) + struct.pack("<2i", (bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2)
    assert len(head) == HEADER
    with open(path, "wb") as f, open(scratch, "rb") as data:
        f.write(head + root + meta + bytes(leaves))
        for block in iter(lambda: data.read(1 << 22), b""):
            f.write(block)
    os.remove(scratch)
    print(f"wrote {path}: {os.path.getsize(path) / 1e6:.1f} MB, {count} tiles, {len(by_hash)} different")


def info(path):
    a = Archive(path)
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    print(json.dumps({"file": os.path.basename(path), "bytes": os.path.getsize(path), "sha256": digest.hexdigest(),
                      "minzoom": a.h["minzoom"], "maxzoom": a.h["maxzoom"], "tile_type": a.h["tile_type"],
                      "tile_compression": a.h["tile_comp"], "tiles": a.h["addressed"]}, indent=1))


def proto(data):
    """(field number, wire type, value) of one protobuf message."""
    at, out = 0, []
    while at < len(data):
        key, shift = 0, 0
        while True:
            b = data[at]; at += 1
            key |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, shift = 0, 0
            while True:
                b = data[at]; at += 1
                value |= (b & 0x7F) << shift
                if not b & 0x80:
                    break
                shift += 7
        elif wire == 2:
            length, shift = 0, 0
            while True:
                b = data[at]; at += 1
                length |= (b & 0x7F) << shift
                if not b & 0x80:
                    break
                shift += 7
            value = data[at:at + length]; at += length
        elif wire == 1:
            value = data[at:at + 8]; at += 8
        elif wire == 5:
            value = data[at:at + 4]; at += 4
        else:
            break
        out.append((number, wire, value))
    return out


def stats(path, zoom):
    a = Archive(path)
    z = zoom if zoom is not None else a.h["maxzoom"]
    counts, sample_keys = {}, {}
    args = argparse.Namespace(bbox=None)
    n = 0
    for x, y in wanted(args, z):
        hit = a.find(tile_id(z, x, y))
        if not hit:
            continue
        n += 1
        if n > 3000:
            break
        raw = a.src.read(a.h["data_off"] + hit[0], hit[1])
        if a.h["tile_comp"] == 2:
            raw = gzip.decompress(raw)
        for number, _, layer in proto(raw):
            if number != 3:
                continue
            fields = proto(layer)
            name = next(v for k, _, v in fields if k == 1).decode()
            keys = [v.decode() for k, _, v in fields if k == 3]
            values = []
            for k, _, v in fields:
                if k == 4:
                    inner = proto(v)
                    values.append(inner[0][2].decode() if inner and inner[0][0] == 1 else None)
            sample_keys.setdefault(name, set()).update(keys)
            for k, _, feature in fields:
                if k != 2:
                    continue
                tags = next((v for kk, _, v in proto(feature) if kk == 2), b"")
                t = varints(tags)
                props = {keys[t[i]]: values[t[i + 1]] for i in range(0, len(t) - 1, 2)}
                key = (name, props.get("kind"), props.get("kind_detail"))
                counts[key] = counts.get(key, 0) + 1
    for name in sorted(sample_keys):
        print(name, "keys:", " ".join(sorted(sample_keys[name])))
    for key, count in sorted(counts.items(), key=lambda kv: (kv[0][0], -kv[1])):
        print(f"{count:8}  {key[0]}  kind={key[1]}  detail={key[2]}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["sizes", "extract", "stats", "info"])
    p.add_argument("source")
    p.add_argument("out", nargs="?")
    p.add_argument("--minzoom", type=int, default=0)
    p.add_argument("--maxzoom", type=int, default=7)
    p.add_argument("--bbox", action="append", help="W,S,E,N; may be given more than once")
    p.add_argument("--slim", action="store_true", help="vector tiles: keep only what the app draws")
    p.add_argument("--zoom", type=int)
    p.add_argument("--name", default="Pilot App Pro map pack")
    p.add_argument("--attribution", default="")
    args = p.parse_args()
    if args.command == "info":
        return info(args.source)
    if args.command == "stats":
        return stats(args.source, args.zoom)
    archive = Archive(args.source)
    print({k: archive.h[k] for k in ("minzoom", "maxzoom", "tile_type", "tile_comp", "internal", "addressed")}, flush=True)
    tiles = plan(archive, args)
    if args.command == "sizes":
        return
    build(args.out, archive, tiles, args, {"name": args.name, "attribution": args.attribution, "source": args.source})
    info(args.out)


if __name__ == "__main__":
    main()
