"""
Определение стандартного COM-интерфейса IStream для потокового чтения
и записи файлов через WPD.
"""

from ctypes import POINTER, c_longlong, c_ulong, c_ulonglong, c_void_p

from comtypes import COMMETHOD, GUID, HRESULT, IUnknown


class IStream(IUnknown):
    """COM-интерфейс IStream ({0000000C-0000-0000-C000-000000000046})."""

    _iid_ = GUID("{0000000C-0000-0000-C000-000000000046}")
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "Read",
            (["in"], c_void_p, "pv"),
            (["in"], c_ulong, "cb"),
            (["out"], POINTER(c_ulong), "pcbRead"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "Write",
            (["in"], c_void_p, "pv"),
            (["in"], c_ulong, "cb"),
            (["out"], POINTER(c_ulong), "pcbWritten"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "Seek",
            (["in"], c_longlong, "dlibMove"),
            (["in"], c_ulong, "dwOrigin"),
            (["out"], POINTER(c_ulonglong), "plibNewPosition"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetSize",
            (["in"], c_ulonglong, "libNewSize"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "CopyTo",
            (["in"], POINTER(IUnknown), "pstm"),
            (["in"], c_ulonglong, "cb"),
            (["out"], POINTER(c_ulonglong), "pcbRead"),
            (["out"], POINTER(c_ulonglong), "pcbWritten"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "Commit",
            (["in"], c_ulong, "grfCommitFlags"),
        ),
        COMMETHOD([], HRESULT, "Revert"),
        COMMETHOD(
            [],
            HRESULT,
            "LockRegion",
            (["in"], c_ulonglong, "libOffset"),
            (["in"], c_ulonglong, "cb"),
            (["in"], c_ulong, "dwLockType"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "UnlockRegion",
            (["in"], c_ulonglong, "libOffset"),
            (["in"], c_ulonglong, "cb"),
            (["in"], c_ulong, "dwLockType"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "Stat",
            (["out"], c_void_p, "pstatstg"),
            (["in"], c_ulong, "grfStatFlag"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "Clone",
            (["out"], POINTER(POINTER(IUnknown)), "ppstm"),
        ),
    ]