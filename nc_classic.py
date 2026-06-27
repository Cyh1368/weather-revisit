#!/usr/bin/env python3
"""
Minimal pure-Python reader for *classic* netCDF (magic ``CDF\\x01``), enough to
pull MADIS hfmetar record variables (stationId / observationTime / temperature)
without scipy or netCDF4 — those drag in numpy/HDF5 and are too heavy for the
2 GB collector box.  Supports 32-bit-offset classic files and record (unlimited-
dimension) variables, which is all MADIS LDAD point files use.

Reference: NetCDF Classic Format spec (the CDF-1 on-disk layout).
"""
import struct

# nc_type code -> (struct format, byte size)
_NC = {1: ("b", 1), 2: ("c", 1), 3: ("h", 2), 4: ("i", 4), 5: ("f", 4), 6: ("d", 8)}
NC_DIMENSION, NC_VARIABLE, NC_ATTRIBUTE = 0x0A, 0x0B, 0x0C


class _R:
    def __init__(self, buf):
        self.b, self.p = buf, 0

    def i4(self):
        v = struct.unpack_from(">i", self.b, self.p)[0]; self.p += 4; return v

    def raw(self, n):
        v = self.b[self.p:self.p + n]; self.p += n; return v

    def name(self):
        n = self.i4()
        s = self.b[self.p:self.p + n]
        self.p += n + (-n % 4)            # padded to 4-byte boundary
        return s.decode("ascii", "replace")

    def skip_atts(self):
        tag = self.i4(); nelems = self.i4()
        if tag == 0 and nelems == 0:
            return
        for _ in range(nelems):
            self.name()
            t = self.i4(); n = self.i4()
            _, sz = _NC[t]
            nb = n * sz
            self.p += nb + (-nb % 4)


def read_record_vars(path, wanted):
    """Return {varname: list-of-values} for the named RECORD variables.

    Numeric vars -> list of Python numbers (one per record).
    char vars    -> list of bytes (the full per-record slab, e.g. b'KSEA\\x00\\x00').
    """
    with open(path, "rb") as f:
        buf = f.read()
    r = _R(buf)
    magic = r.raw(4)
    if magic[:3] != b"CDF" or magic[3] != 1:
        raise ValueError(f"not classic CDF-1: {magic!r}")
    numrecs = r.i4()

    # dimensions
    tag = r.i4(); ndims = r.i4()
    dim_len = []
    if tag == NC_DIMENSION:
        for _ in range(ndims):
            r.name(); dim_len.append(r.i4())     # 0 marks the unlimited dim
    else:
        ndims = 0
    r.skip_atts()                                # global attributes

    # variables
    tag = r.i4(); nvars = r.i4()
    if tag != NC_VARIABLE:
        nvars = 0
    vars_meta = []          # (name, dimids, nc_type, vsize, begin, is_record)
    for _ in range(nvars):
        name = r.name()
        nd = r.i4()
        dimids = [r.i4() for _ in range(nd)]
        r.skip_atts()
        nc_type = r.i4(); vsize = r.i4(); begin = r.i4()
        is_rec = bool(dimids) and dim_len[dimids[0]] == 0
        vars_meta.append((name, dimids, nc_type, vsize, begin, is_rec))

    recsize = sum(v[3] for v in vars_meta if v[5])   # sum vsize of record vars

    out = {}
    for name, dimids, nc_type, vsize, begin, is_rec in vars_meta:
        if name not in wanted or not is_rec:
            continue
        fmt, sz = _NC[nc_type]
        # bytes per record for this var = product of non-record dim lengths * sz
        per = 1
        for d in dimids[1:]:
            per *= dim_len[d]
        nbytes = per * sz
        if nc_type == 2:                              # char -> raw slab per record
            out[name] = [buf[begin + k * recsize: begin + k * recsize + nbytes]
                         for k in range(numrecs)]
        else:
            vals = []
            for k in range(numrecs):
                off = begin + k * recsize
                vals.append(struct.unpack_from(">" + fmt * per, buf, off)
                            if per > 1 else
                            struct.unpack_from(">" + fmt, buf, off)[0])
            out[name] = vals
    return out
