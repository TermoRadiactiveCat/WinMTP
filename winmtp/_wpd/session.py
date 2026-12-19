"""
Низкоуровневая реализация операций WPD (обнаружение устройств,
перебор объектов, IStream-передача файлов, постоянные сессии
и односессионное удаление).
"""

import ctypes
import os
import time
import uuid
from ctypes import wintypes
from typing import Callable, Dict, List, Optional, Tuple

import comtypes
import comtypes.client

from ..code.exceptions import (
    MTPCancelledError,
    MTPDeviceNotFoundError,
    MTPError,
    MTPFileExistsError,
    MTPPathNotFoundError,
    MTPPermissionError,
)
from ..code.models import MTPDeviceInfo, MTPItem
from .com_thread import get_wpd_libs, run_in_com_thread
from .guids import (
    FMTID_CLIENT,
    FMTID_OBJECT,
    FMTID_RESOURCE,
    FMTID_STORAGE,
    GENERIC_READ,
    GENERIC_WRITE,
    PORTABLE_DEVICE_DELETE_NO_RECURSION,
    PORTABLE_DEVICE_DELETE_WITH_RECURSION,
    STGM_READ,
    WPD_CONTENT_TYPE_FOLDER,
    WPD_CONTENT_TYPE_FUNCTIONAL_OBJECT,
    WPD_CONTENT_TYPE_GENERIC_FILE,
    WPD_DEVICE_OBJECT_ID,
    make_property_key,
)
from .istream import IStream

# Реестр открытых постоянных сессий (живет строго внутри COM-потока)
_ACTIVE_SESSIONS: Dict[str, object] = {}


# =============================================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ СОЗДАНИЯ И ОТКРЫТИЯ УСТРОЙСТВА
# =============================================================================

def _create_client_info(wpd_api, wpd_types, read_only: bool = True):
    info = comtypes.client.CreateObject(
        wpd_types.PortableDeviceValues,
        interface=wpd_api.IPortableDeviceValues,
    )
    access = GENERIC_READ if read_only else (GENERIC_READ | GENERIC_WRITE)
    info.SetStringValue(
        make_property_key(wpd_api, FMTID_CLIENT, 2), "winmtp"
    )
    info.SetUnsignedIntegerValue(
        make_property_key(wpd_api, FMTID_CLIENT, 3), 0
    )
    info.SetUnsignedIntegerValue(
        make_property_key(wpd_api, FMTID_CLIENT, 4), 1
    )
    info.SetUnsignedIntegerValue(
        make_property_key(wpd_api, FMTID_CLIENT, 5), 0
    )
    info.SetUnsignedIntegerValue(
        make_property_key(wpd_api, FMTID_CLIENT, 8), access
    )
    return info


def _open_device_raw(device_id: str, read_only: bool = True):
    wpd_api, wpd_types = get_wpd_libs()
    client_info = _create_client_info(
        wpd_api, wpd_types, read_only=read_only
    )
    device = comtypes.client.CreateObject(
        wpd_api.PortableDevice,
        interface=wpd_api.IPortableDevice,
    )
    try:
        device.Open(device_id, client_info)
    except comtypes.COMError as e:
        hr = e.hresult if getattr(e, "hresult", None) is not None else None
        raise MTPDeviceNotFoundError(
            f"Failed to open MTP device '{device_id}'", hresult=hr
        ) from e
    return device


def _close_device_quietly(device) -> None:
    if device is not None:
        try:
            device.Close()
        except Exception:
            pass


# =============================================================================
# ОБНАРУЖЕНИЕ УСТРОЙСТВ (SETUPAPI + FALLBACK НА IPortableDeviceManager)
# =============================================================================

def _enum_via_setupapi() -> List[str]:
    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", wintypes.BYTE * 8),
        ]

    class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("InterfaceClassGuid", GUID),
            ("Flags", wintypes.DWORD),
            ("Reserved", ctypes.c_size_t),
        ]

    wpd_guid = GUID(
        0x6AC27878,
        0xA6FA,
        0x4155,
        (wintypes.BYTE * 8)(
            0xBA, 0x85, 0xF9, 0x8F, 0x49, 0x1D, 0x4F, 0x33
        ),
    )
    DIGCF_PRESENT = 0x00000002
    DIGCF_DEVICEINTERFACE = 0x00000010
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.POINTER(GUID),
        wintypes.LPCWSTR,
        wintypes.HWND,
        wintypes.DWORD,
    ]
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(GUID),
        wintypes.DWORD,
        ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
    ]
    setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    h_dev_info = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(wpd_guid),
        None,
        None,
        DIGCF_PRESENT | DIGCF_DEVICEINTERFACE,
    )
    if not h_dev_info or h_dev_info == INVALID_HANDLE_VALUE:
        return []

    found: List[str] = []
    cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
    device_path_offset = ctypes.sizeof(wintypes.DWORD)

    try:
        idx = 0
        while True:
            if_data = SP_DEVICE_INTERFACE_DATA()
            if_data.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                h_dev_info,
                None,
                ctypes.byref(wpd_guid),
                idx,
                ctypes.byref(if_data),
            ):
                break
            idx += 1
            req_size = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                h_dev_info,
                ctypes.byref(if_data),
                None,
                0,
                ctypes.byref(req_size),
                None,
            )
            if req_size.value <= device_path_offset:
                continue
            raw_buf = ctypes.create_string_buffer(req_size.value)
            ctypes.cast(
                raw_buf, ctypes.POINTER(wintypes.DWORD)
            )[0] = cb_size
            if setupapi.SetupDiGetDeviceInterfaceDetailW(
                h_dev_info,
                ctypes.byref(if_data),
                raw_buf,
                req_size.value,
                None,
                None,
            ):
                path_addr = (
                    ctypes.addressof(raw_buf) + device_path_offset
                )
                dev_path = ctypes.wstring_at(path_addr)
                if dev_path:
                    found.append(dev_path)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(h_dev_info)
    return found


def _enum_via_device_manager() -> List[str]:
    """
    Резервный способ получения списка устройств
    через IPortableDeviceManager.
    """
    wpd_api, _ = get_wpd_libs()
    try:
        dev_mgr = comtypes.client.CreateObject(
            wpd_api.PortableDeviceManager,
            interface=wpd_api.IPortableDeviceManager,
        )
        _, count = dev_mgr.GetDevices(None, 0)
        if not count:
            return []
        ids_arr = (ctypes.c_wchar_p * count)()
        dev_mgr.GetDevices(ids_arr, count)
        return [dev_id for dev_id in ids_arr if dev_id]
    except Exception:
        return []


def _get_name_from_device(device_id: str) -> str:
    wpd_api, wpd_types = get_wpd_libs()
    device = None
    try:
        device = _open_device_raw(device_id, read_only=True)
        content = device.Content()
        properties = content.Properties()
        keys = comtypes.client.CreateObject(
            wpd_types.PortableDeviceKeyCollection,
            interface=wpd_api.IPortableDeviceKeyCollection,
        )
        key_friendly = make_property_key(wpd_api, FMTID_CLIENT, 12)
        keys.Add(key_friendly)
        vals = properties.GetValues(WPD_DEVICE_OBJECT_ID, keys)
        return vals.GetStringValue(key_friendly).strip()
    except Exception:
        return ""
    finally:
        _close_device_quietly(device)


def _get_device_storage_stats_raw(device_id: str) -> Tuple[int, int]:
    wpd_api, wpd_types = get_wpd_libs()
    total_bytes = 0
    free_bytes = 0
    device = None
    try:
        device = _open_device_raw(device_id, read_only=True)
        content = device.Content()
        properties = content.Properties()
        enum_objs = content.EnumObjects(
            0, WPD_DEVICE_OBJECT_ID, None
        )
        key_capacity = make_property_key(wpd_api, FMTID_STORAGE, 4)
        key_free = make_property_key(wpd_api, FMTID_STORAGE, 5)
        while True:
            obj_ids, fetched = enum_objs.Next(1)
            if fetched == 0 or not obj_ids:
                break
            oid = obj_ids if isinstance(obj_ids, str) else obj_ids[0]
            if not isinstance(oid, str) or not oid:
                continue
            keys = comtypes.client.CreateObject(
                wpd_types.PortableDeviceKeyCollection,
                interface=wpd_api.IPortableDeviceKeyCollection,
            )
            keys.Add(key_capacity)
            keys.Add(key_free)
            try:
                vals = properties.GetValues(oid, keys)
                total_bytes += vals.GetUnsignedLargeIntegerValue(
                    key_capacity
                )
                free_bytes += vals.GetUnsignedLargeIntegerValue(
                    key_free
                )
            except Exception:
                continue
    except Exception:
        pass
    finally:
        _close_device_quietly(device)
    return total_bytes, free_bytes


def get_connected_devices() -> List[MTPDeviceInfo]:
    def _impl() -> List[MTPDeviceInfo]:
        raw_ids = _enum_via_setupapi()
        if not raw_ids:
            raw_ids = _enum_via_device_manager()
        seen = set()
        unique_ids = [
            x
            for x in raw_ids
            if x and not (x in seen or seen.add(x))
        ]
        devices: List[MTPDeviceInfo] = []
        for dev_id in unique_ids:
            friendly_name = (
                _get_name_from_device(dev_id) or "MTP Device"
            )
            total_b, free_b = _get_device_storage_stats_raw(dev_id)
            devices.append(
                MTPDeviceInfo(
                    device_id=dev_id,
                    friendly_name=friendly_name,
                    total_bytes=total_b,
                    free_bytes=free_b,
                )
            )
        return devices

    return run_in_com_thread(_impl, timeout=20.0)


def get_device_storage_stats(device_id: str) -> Tuple[int, int]:
    return run_in_com_thread(
        lambda: _get_device_storage_stats_raw(device_id),
        timeout=15.0,
    )


# =============================================================================
# ЧТЕНИЕ СВОЙСТВ ОБЪЕКТОВ И ПЕРЕБОР ДИРЕКТОРИЙ
# =============================================================================

def _build_item_keys(wpd_api, wpd_types):
    key_name = make_property_key(wpd_api, FMTID_OBJECT, 4)
    key_ctype = make_property_key(wpd_api, FMTID_OBJECT, 7)
    key_size = make_property_key(wpd_api, FMTID_OBJECT, 11)
    key_orig_name = make_property_key(wpd_api, FMTID_OBJECT, 12)
    key_created = make_property_key(wpd_api, FMTID_OBJECT, 18)
    key_modified = make_property_key(wpd_api, FMTID_OBJECT, 19)
    keys = comtypes.client.CreateObject(
        wpd_types.PortableDeviceKeyCollection,
        interface=wpd_api.IPortableDeviceKeyCollection,
    )
    for k in (
        key_name,
        key_orig_name,
        key_ctype,
        key_size,
        key_modified,
        key_created,
    ):
        keys.Add(k)
    return (
        keys,
        key_name,
        key_orig_name,
        key_ctype,
        key_size,
        key_modified,
        key_created,
    )


def _read_item_props(
    device_id: str,
    object_id: str,
    parent_id: str,
    properties,
    keys,
    key_name,
    key_orig_name,
    key_ctype,
    key_size,
    key_modified,
    key_created,
) -> Optional[MTPItem]:
    try:
        vals = properties.GetValues(object_id, keys)
    except Exception:
        return None

    name = ""
    try:
        name = vals.GetStringValue(key_orig_name)
    except Exception:
        pass
    if not name:
        try:
            name = vals.GetStringValue(key_name)
        except Exception:
            name = object_id

    is_dir = False
    try:
        ctype = vals.GetGuidValue(key_ctype)
        if ctype in (
            WPD_CONTENT_TYPE_FOLDER,
            WPD_CONTENT_TYPE_FUNCTIONAL_OBJECT,
        ):
            is_dir = True
    except Exception:
        pass

    size_bytes = 0
    if not is_dir:
        try:
            size_bytes = vals.GetUnsignedLargeIntegerValue(key_size)
        except Exception:
            size_bytes = 0

    ctime = 0.0
    try:
        vt_created = vals.GetFloatValue(key_created)
        if vt_created > 0:
            ctime = (vt_created - 25569.0) * 86400.0
    except Exception:
        pass

    mtime = 0.0
    try:
        vt_modified = vals.GetFloatValue(key_modified)
        if vt_modified > 0:
            mtime = (vt_modified - 25569.0) * 86400.0
    except Exception:
        pass
    if mtime <= 0.0:
        mtime = ctime

    return MTPItem(
        device_id=device_id,
        object_id=object_id,
        parent_id=parent_id,
        name=name,
        is_dir=is_dir,
        size_bytes=size_bytes,
        mtime=mtime,
        ctime=ctime,
    )


def _list_dir_with_content(
    device_id: str, content, parent_object_id: str
) -> List[MTPItem]:
    wpd_api, wpd_types = get_wpd_libs()
    properties = content.Properties()
    (
        keys,
        key_name,
        key_orig_name,
        key_ctype,
        key_size,
        key_modified,
        key_created,
    ) = _build_item_keys(wpd_api, wpd_types)

    items: List[MTPItem] = []
    enum_objs = content.EnumObjects(0, parent_object_id, None)
    while True:
        obj_ids, fetched = enum_objs.Next(1)
        if fetched == 0 or not obj_ids:
            break
        oid = obj_ids if isinstance(obj_ids, str) else obj_ids[0]
        if not isinstance(oid, str) or not oid:
            continue
        item = _read_item_props(
            device_id=device_id,
            object_id=oid,
            parent_id=parent_object_id,
            properties=properties,
            keys=keys,
            key_name=key_name,
            key_orig_name=key_orig_name,
            key_ctype=key_ctype,
            key_size=key_size,
            key_modified=key_modified,
            key_created=key_created,
        )
        if item is not None:
            items.append(item)
    return items


def list_dir(
    device_id: str,
    parent_object_id: str = WPD_DEVICE_OBJECT_ID,
) -> List[MTPItem]:
    def _impl() -> List[MTPItem]:
        device = _open_device_raw(device_id, read_only=True)
        try:
            return _list_dir_with_content(
                device_id, device.Content(), parent_object_id
            )
        finally:
            _close_device_quietly(device)

    return run_in_com_thread(_impl, timeout=20.0)


# =============================================================================
# РЕЗОЛВИНГ ПУТЕЙ И СОЗДАНИЕ ПАПОК
# =============================================================================

def _resolve_segments_with_content(
    device_id: str,
    content,
    segments: List[str],
) -> MTPItem:
    curr_oid = WPD_DEVICE_OBJECT_ID
    found_item: Optional[MTPItem] = None
    for idx, seg in enumerate(segments):
        children = _list_dir_with_content(
            device_id, content, curr_oid
        )
        is_last = idx == len(segments) - 1
        match = next(
            (
                c
                for c in children
                if c.name.lower() == seg.lower()
                and (is_last or c.is_dir)
            ),
            None,
        )
        if match is None:
            raise MTPPathNotFoundError(
                f"MTP path segment '{seg}' not found in "
                f"'{'/'.join(segments)}'"
            )
        curr_oid = match.object_id
        found_item = match
    if found_item is None:
        raise MTPPathNotFoundError("Empty path segments")
    return found_item


def resolve_path_item(device_id: str, segments: List[str]) -> MTPItem:
    def _impl() -> MTPItem:
        device = _open_device_raw(device_id, read_only=True)
        try:
            return _resolve_segments_with_content(
                device_id, device.Content(), segments
            )
        finally:
            _close_device_quietly(device)

    return run_in_com_thread(_impl, timeout=30.0)


def _create_folder_with_content(
    content,
    parent_object_id: str,
    folder_name: str,
) -> str:
    wpd_api, wpd_types = get_wpd_libs()
    if not parent_object_id or parent_object_id == WPD_DEVICE_OBJECT_ID:
        raise ValueError(
            "Cannot create folder directly in DEVICE root"
        )
    values = comtypes.client.CreateObject(
        wpd_types.PortableDeviceValues,
        interface=wpd_api.IPortableDeviceValues,
    )
    values.SetStringValue(
        make_property_key(wpd_api, FMTID_OBJECT, 3),
        parent_object_id,
    )
    values.SetStringValue(
        make_property_key(wpd_api, FMTID_OBJECT, 4),
        folder_name,
    )
    values.SetGuidValue(
        make_property_key(wpd_api, FMTID_OBJECT, 7),
        WPD_CONTENT_TYPE_FOLDER,
    )
    return content.CreateObjectWithPropertiesOnly(values) or ""


def _resolve_or_create_folder_with_content(
    device_id: str,
    content,
    segments: List[str],
    create_missing: bool = True,
    base_parent_oid: str = WPD_DEVICE_OBJECT_ID,
    start_index: int = 0,
) -> str:
    current_oid = base_parent_oid
    for seg in segments[start_index:]:
        children = _list_dir_with_content(
            device_id, content, current_oid
        )
        match = next(
            (
                c
                for c in children
                if c.is_dir and c.name.lower() == seg.lower()
            ),
            None,
        )
        if match is not None:
            current_oid = match.object_id
        elif create_missing:
            if current_oid == WPD_DEVICE_OBJECT_ID:
                raise MTPPathNotFoundError(
                    f"Storage '{seg}' not found on MTP device"
                )
            created_oid = ""
            try:
                created_oid = _create_folder_with_content(
                    content, current_oid, seg
                )
            except comtypes.COMError:
                time.sleep(0.15)
            if created_oid:
                current_oid = created_oid
            else:
                children = _list_dir_with_content(
                    device_id, content, current_oid
                )
                match = next(
                    (
                        c
                        for c in children
                        if c.is_dir
                        and c.name.lower() == seg.lower()
                    ),
                    None,
                )
                if match is None:
                    raise MTPError(
                        f"Failed to create or resolve folder "
                        f"'{seg}' on MTP device"
                    )
                current_oid = match.object_id
        else:
            raise MTPPathNotFoundError(
                f"MTP folder '{seg}' not found"
            )
    return current_oid


def resolve_or_create_folder(
    device_id: str,
    segments: List[str],
    create_missing: bool = True,
    base_parent_oid: str = WPD_DEVICE_OBJECT_ID,
    start_index: int = 0,
) -> str:
    def _impl() -> str:
        device = _open_device_raw(
            device_id, read_only=not create_missing
        )
        try:
            return _resolve_or_create_folder_with_content(
                device_id=device_id,
                content=device.Content(),
                segments=segments,
                create_missing=create_missing,
                base_parent_oid=base_parent_oid,
                start_index=start_index,
            )
        finally:
            _close_device_quietly(device)

    return run_in_com_thread(_impl, timeout=60.0)


# =============================================================================
# ПЕРЕДАЧА ФАЙЛОВ (DOWNLOAD / UPLOAD)
# =============================================================================

def _download_with_content(
    content,
    object_id: str,
    local_path: str,
    total_size: int = 0,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    wpd_api, _ = get_wpd_libs()
    p_stream = None
    p_stream_unk = None
    cancelled = False
    try:
        resources = content.Transfer()
        res_default = make_property_key(wpd_api, FMTID_RESOURCE, 0)
        optimal_size_val, p_stream_unk = resources.GetStream(
            object_id,
            res_default,
            STGM_READ,
            0,
        )
        p_stream = p_stream_unk.QueryInterface(IStream)
        chunk_size = (
            optimal_size_val if optimal_size_val else (1024 * 1024)
        )
        copied = 0
        with open(local_path, "wb") as f:
            buffer = ctypes.create_string_buffer(chunk_size)
            ptr = ctypes.cast(buffer, ctypes.c_void_p)
            while True:
                if cancel_check and cancel_check():
                    cancelled = True
                    raise MTPCancelledError(
                        "Download cancelled by user"
                    )
                bytes_read = p_stream.Read(ptr, chunk_size)
                if not bytes_read:
                    break
                f.write(buffer.raw[:bytes_read])
                copied += bytes_read
                if progress_cb:
                    progress_cb(copied, total_size)
    finally:
        p_stream = None
        p_stream_unk = None
        if cancelled:
            try:
                os.remove(local_path)
            except OSError:
                pass


def download_file(
    device_id: str,
    object_id: str,
    local_path: str,
    total_size: int = 0,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    def _impl() -> None:
        device = _open_device_raw(device_id, read_only=True)
        try:
            _download_with_content(
                content=device.Content(),
                object_id=object_id,
                local_path=local_path,
                total_size=total_size,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        finally:
            _close_device_quietly(device)

    run_in_com_thread(_impl, timeout=None)


def _upload_with_content(
    device_id: str,
    content,
    parent_object_id: str,
    local_path: str,
    file_name: str,
    overwrite: bool = True,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> str:
    wpd_api, wpd_types = get_wpd_libs()
    if not parent_object_id or parent_object_id == WPD_DEVICE_OBJECT_ID:
        raise ValueError("Cannot upload directly to DEVICE root")
    file_size = os.path.getsize(local_path)

    existing_items = _list_dir_with_content(
        device_id, content, parent_object_id
    )
    for item in existing_items:
        if item.name.lower() == file_name.lower():
            if not overwrite:
                raise MTPFileExistsError(
                    f"File '{file_name}' already exists on device"
                )
            if item.is_dir:
                raise MTPFileExistsError(
                    f"Cannot overwrite directory '{file_name}' "
                    f"with a file"
                )
            _delete_single_with_content(content, item.object_id)
            break

    def _build_values(use_orig_name: bool):
        vals = comtypes.client.CreateObject(
            wpd_types.PortableDeviceValues,
            interface=wpd_api.IPortableDeviceValues,
        )
        vals.SetStringValue(
            make_property_key(wpd_api, FMTID_OBJECT, 3),
            parent_object_id,
        )
        if use_orig_name:
            vals.SetStringValue(
                make_property_key(wpd_api, FMTID_OBJECT, 12),
                file_name,
            )
        else:
            vals.SetStringValue(
                make_property_key(wpd_api, FMTID_OBJECT, 4),
                file_name,
            )
        vals.SetGuidValue(
            make_property_key(wpd_api, FMTID_OBJECT, 7),
            WPD_CONTENT_TYPE_GENERIC_FILE,
        )
        vals.SetUnsignedLargeIntegerValue(
            make_property_key(wpd_api, FMTID_OBJECT, 11),
            file_size,
        )
        return vals

    # Пустые файлы (0 байт) создаются без IStream
    # (Android MTP падает на 0-байтном потоке)
    if file_size == 0:
        try:
            new_oid = content.CreateObjectWithPropertiesOnly(
                _build_values(True)
            )
        except comtypes.COMError:
            new_oid = content.CreateObjectWithPropertiesOnly(
                _build_values(False)
            )
        if progress_cb:
            progress_cb(0, 0)
        return new_oid or ""

    p_stream = None
    p_stream_unk = None
    try:
        try:
            p_stream_unk, optimal_size_val, _ = (
                content.CreateObjectWithPropertiesAndData(
                    _build_values(True), 0
                )
            )
        except comtypes.COMError:
            p_stream_unk, optimal_size_val, _ = (
                content.CreateObjectWithPropertiesAndData(
                    _build_values(False), 0
                )
            )

        p_stream = p_stream_unk.QueryInterface(IStream)
        chunk_size = (
            optimal_size_val if optimal_size_val else (1024 * 1024)
        )
        uploaded = 0
        with open(local_path, "rb") as f:
            while True:
                if cancel_check and cancel_check():
                    raise MTPCancelledError(
                        "Upload cancelled by user"
                    )
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                buffer = ctypes.create_string_buffer(chunk)
                ptr = ctypes.cast(buffer, ctypes.c_void_p)
                bytes_written = p_stream.Write(ptr, len(chunk))
                uploaded += bytes_written
                if progress_cb:
                    progress_cb(uploaded, file_size)
        p_stream.Commit(0)
    finally:
        p_stream = None
        p_stream_unk = None

    # Получаем актуальный object_id загруженного файла
    refreshed = _list_dir_with_content(
        device_id, content, parent_object_id
    )
    for item in refreshed:
        if (
            not item.is_dir
            and item.name.lower() == file_name.lower()
        ):
            return item.object_id
    return ""


def upload_file(
    device_id: str,
    parent_object_id: str,
    local_path: str,
    file_name: str,
    overwrite: bool = True,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> str:
    def _impl() -> str:
        device = _open_device_raw(device_id, read_only=False)
        try:
            return _upload_with_content(
                device_id=device_id,
                content=device.Content(),
                parent_object_id=parent_object_id,
                local_path=local_path,
                file_name=file_name,
                overwrite=overwrite,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        finally:
            _close_device_quietly(device)

    return run_in_com_thread(_impl, timeout=None)


# =============================================================================
# УДАЛЕНИЕ И ПЕРЕИМЕНОВАНИЕ
# =============================================================================

def _extract_delete_hresult(wpd_api, results) -> int:
    if results is not None and hasattr(results, "GetCount"):
        cnt = ctypes.c_ulong(0)
        results.GetCount(ctypes.byref(cnt))
        if cnt.value > 0:
            res_pv = wpd_api.tag_inner_PROPVARIANT()
            ret = results.GetAt(0, res_pv)
            target_pv = (
                ret
                if isinstance(ret, wpd_api.tag_inner_PROPVARIANT)
                else res_pv
            )
            return (
                ctypes.c_long.from_address(
                    ctypes.addressof(target_pv) + 8
                ).value
                & 0xFFFFFFFF
            )
    return 0


def _delete_single_with_content(content, object_id: str) -> None:
    wpd_api, wpd_types = get_wpd_libs()
    collection = comtypes.client.CreateObject(
        wpd_types.PortableDevicePropVariantCollection,
        interface=wpd_api.IPortableDevicePropVariantCollection,
    )
    bstr_ptr = ctypes.windll.oleaut32.SysAllocString(object_id)
    if not bstr_ptr:
        raise MemoryError("SysAllocString failed")
    try:
        pv = wpd_api.tag_inner_PROPVARIANT()
        pv.vt = 8  # VT_BSTR
        ctypes.memmove(
            ctypes.addressof(pv) + 8,
            ctypes.byref(ctypes.c_void_p(bstr_ptr)),
            ctypes.sizeof(ctypes.c_void_p),
        )
        collection.Add(pv)
        results = content.Delete(
            PORTABLE_DEVICE_DELETE_NO_RECURSION, collection
        )
        hr = _extract_delete_hresult(wpd_api, results)
        if hr == 0x80070091:  # ERROR_DIR_NOT_EMPTY
            results = content.Delete(
                PORTABLE_DEVICE_DELETE_WITH_RECURSION,
                collection,
            )
            hr = _extract_delete_hresult(wpd_api, results)
        if hr == 0x80070005:  # E_ACCESSDENIED
            raise MTPPermissionError(
                f"Access denied while deleting '{object_id}'",
                hresult=hr,
            )
        if hr >= 0x80000000:
            raise MTPError(
                f"Device rejected delete for '{object_id}'",
                hresult=hr,
            )
    finally:
        ctypes.windll.oleaut32.SysFreeString(bstr_ptr)


def delete_object(device_id: str, object_id: str) -> None:
    def _impl() -> None:
        time.sleep(0.1)
        device = _open_device_raw(device_id, read_only=False)
        try:
            _delete_single_with_content(
                device.Content(), object_id
            )
        finally:
            _close_device_quietly(device)

    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            run_in_com_thread(_impl, timeout=60.0)
            return
        except TimeoutError:
            raise
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(0.35)
    if last_err is not None:
        raise last_err


def _delete_tree_with_content(
    device_id: str,
    content,
    segments: List[str],
    fallback_oid: str = "",
    is_dir_hint: bool = True,
    recursive: bool = True,
    progress_cb: Optional[
        Callable[[str, int, int], None]
    ] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    target_oid = fallback_oid
    target_name = segments[-1] if segments else fallback_oid
    is_dir = is_dir_hint
    if segments:
        found = _resolve_segments_with_content(
            device_id, content, segments
        )
        target_oid = found.object_id
        target_name = found.name
        is_dir = found.is_dir

    if not target_oid or target_oid == WPD_DEVICE_OBJECT_ID:
        raise MTPPathNotFoundError(
            f"Invalid MTP target '{target_name}'"
        )

    if is_dir and not recursive:
        children = _list_dir_with_content(
            device_id, content, target_oid
        )
        if children:
            raise OSError(
                f"Directory not empty: '{target_name}'"
            )

    delete_queue: List[Tuple[str, str]] = []

    def _collect_post_order(
        oid: str, name: str, folder_flag: bool
    ) -> None:
        if cancel_check and cancel_check():
            raise MTPCancelledError(
                "Delete cancelled by user"
            )
        if folder_flag:
            for child in _list_dir_with_content(
                device_id, content, oid
            ):
                _collect_post_order(
                    child.object_id, child.name, child.is_dir
                )
        delete_queue.append((oid, name))

    _collect_post_order(target_oid, target_name, is_dir)
    total_items = len(delete_queue)
    for idx, (oid, name) in enumerate(delete_queue):
        if cancel_check and cancel_check():
            raise MTPCancelledError(
                "Delete cancelled by user"
            )
        if progress_cb:
            progress_cb(name, idx, total_items)
        _delete_single_with_content(content, oid)
        if progress_cb:
            progress_cb(name, idx + 1, total_items)


def delete_tree_in_single_session(
    device_id: str,
    segments: List[str],
    fallback_oid: str,
    is_dir_hint: bool,
    progress_cb: Optional[
        Callable[[str, int, int], None]
    ] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    def _impl() -> None:
        device = _open_device_raw(device_id, read_only=False)
        try:
            _delete_tree_with_content(
                device_id=device_id,
                content=device.Content(),
                segments=segments,
                fallback_oid=fallback_oid,
                is_dir_hint=is_dir_hint,
                recursive=True,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        finally:
            _close_device_quietly(device)

    run_in_com_thread(_impl, timeout=60.0)


def _rename_with_content(
    content, object_id: str, new_name: str
) -> None:
    wpd_api, wpd_types = get_wpd_libs()
    properties = content.Properties()
    values = comtypes.client.CreateObject(
        wpd_types.PortableDeviceValues,
        interface=wpd_api.IPortableDeviceValues,
    )
    values.SetStringValue(
        make_property_key(wpd_api, FMTID_OBJECT, 4), new_name
    )
    values.SetStringValue(
        make_property_key(wpd_api, FMTID_OBJECT, 12), new_name
    )
    try:
        properties.SetValues(object_id, values)
    except comtypes.COMError as e:
        hr = e.hresult if getattr(e, "hresult", None) is not None else None
        raise MTPError(
            f"Failed to rename object '{object_id}' "
            f"to '{new_name}'",
            hresult=hr,
        ) from e


def rename_object(
    device_id: str, object_id: str, new_name: str
) -> None:
    def _impl() -> None:
        device = _open_device_raw(device_id, read_only=False)
        try:
            _rename_with_content(
                device.Content(), object_id, new_name
            )
        finally:
            _close_device_quietly(device)

    run_in_com_thread(_impl, timeout=30.0)


# =============================================================================
# УПРАВЛЕНИЕ ПОСТОЯННЫМИ СЕССИЯМИ (ДЛЯ MTPSession)
# =============================================================================

def open_persistent_session(
    device_id: str, read_only: bool = False
) -> str:
    def _impl() -> str:
        device = _open_device_raw(
            device_id, read_only=read_only
        )
        sid = uuid.uuid4().hex
        _ACTIVE_SESSIONS[sid] = (device_id, device)
        return sid

    return run_in_com_thread(_impl, timeout=20.0)


def close_persistent_session(session_id: str) -> None:
    def _impl() -> None:
        entry = _ACTIVE_SESSIONS.pop(session_id, None)
        if entry is not None:
            _, device = entry
            _close_device_quietly(device)

    try:
        run_in_com_thread(_impl, timeout=10.0)
    except Exception:
        pass


def _get_session_device(session_id: str):
    entry = _ACTIVE_SESSIONS.get(session_id)
    if entry is None:
        raise RuntimeError(
            "MTPSession is closed or invalid"
        )
    return entry


def session_list_dir(
    session_id: str, segments: List[str]
) -> List[MTPItem]:
    def _impl() -> List[MTPItem]:
        device_id, device = _get_session_device(session_id)
        content = device.Content()
        if not segments:
            return _list_dir_with_content(
                device_id, content, WPD_DEVICE_OBJECT_ID
            )
        target = _resolve_segments_with_content(
            device_id, content, segments
        )
        if not target.is_dir:
            raise NotADirectoryError(
                f"Not a directory: {'/'.join(segments)}"
            )
        return _list_dir_with_content(
            device_id, content, target.object_id
        )

    return run_in_com_thread(_impl, timeout=30.0)


def session_mkdir(
    session_id: str,
    segments: List[str],
    parents: bool = False,
    exist_ok: bool = False,
) -> str:
    def _impl() -> str:
        device_id, device = _get_session_device(session_id)
        content = device.Content()
        try:
            existing = _resolve_segments_with_content(
                device_id, content, segments
            )
            if exist_ok and existing.is_dir:
                return existing.object_id
            raise MTPFileExistsError(
                f"Path already exists: {'/'.join(segments)}"
            )
        except MTPPathNotFoundError:
            pass

        if not parents and len(segments) > 1:
            parent_item = _resolve_segments_with_content(
                device_id, content, segments[:-1]
            )
            if not parent_item.is_dir:
                raise NotADirectoryError(
                    f"Parent is not a directory: "
                    f"{'/'.join(segments[:-1])}"
                )
            return _resolve_or_create_folder_with_content(
                device_id=device_id,
                content=content,
                segments=segments,
                create_missing=True,
                base_parent_oid=parent_item.object_id,
                start_index=len(segments) - 1,
            )

        return _resolve_or_create_folder_with_content(
            device_id=device_id,
            content=content,
            segments=segments,
            create_missing=True,
        )

    return run_in_com_thread(_impl, timeout=60.0)


def session_upload_file(
    session_id: str,
    folder_segments: List[str],
    local_path: str,
    file_name: str,
    overwrite: bool = True,
    on_progress: Optional[
        Callable[[int, int], None]
    ] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> str:
    def _impl() -> str:
        device_id, device = _get_session_device(session_id)
        content = device.Content()
        folder_item = _resolve_segments_with_content(
            device_id, content, folder_segments
        )
        if not folder_item.is_dir:
            raise NotADirectoryError(
                f"Target is not a directory: "
                f"{'/'.join(folder_segments)}"
            )
        return _upload_with_content(
            device_id=device_id,
            content=content,
            parent_object_id=folder_item.object_id,
            local_path=local_path,
            file_name=file_name,
            overwrite=overwrite,
            progress_cb=on_progress,
            cancel_check=cancel_check,
        )

    return run_in_com_thread(_impl, timeout=None)


def session_download_file(
    session_id: str,
    segments: List[str],
    local_path: str,
    on_progress: Optional[
        Callable[[int, int], None]
    ] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    def _impl() -> None:
        device_id, device = _get_session_device(session_id)
        content = device.Content()
        item = _resolve_segments_with_content(
            device_id, content, segments
        )
        if item.is_dir:
            raise IsADirectoryError(
                f"Cannot download directory directly: "
                f"{'/'.join(segments)}"
            )
        _download_with_content(
            content=content,
            object_id=item.object_id,
            local_path=local_path,
            total_size=item.size_bytes,
            progress_cb=on_progress,
            cancel_check=cancel_check,
        )

    run_in_com_thread(_impl, timeout=None)


def session_delete(
    session_id: str,
    segments: List[str],
    recursive: bool = False,
    on_progress: Optional[
        Callable[[str, int, int], None]
    ] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    # Находим целевой объект (быстрый вызов, таймаут 30с)
    def _resolve_target() -> None:
        device_id, device = _get_session_device(session_id)
        content = device.Content()
        found = _resolve_segments_with_content(device_id, content, segments)
        if not found.object_id or found.object_id == WPD_DEVICE_OBJECT_ID:
            raise MTPPathNotFoundError(f"Invalid MTP target '{found.name}'")
        if found.is_dir and not recursive:
            if _list_dir_with_content(device_id, content, found.object_id):
                raise OSError(f"Directory not empty: '{found.name}'")
        return found
    
    target = run_in_com_thread(_resolve_target, timeout=30.0)

    # 2. Собираем дерево снизу вверх по одной папке за раз (каждый listdir с таймаутом 30с)
    delete_queue: List[Tuple[str, str]] = []
    stack: List[Tuple[str, str, bool, bool]] = [
        (target.object_id, target.name, target.is_dir, False)
    ]

    while stack:
        if cancel_check and cancel_check():
            raise MTPCancelledError("Delete cancelled by user")
        
        oid, name, is_dir, visited = stack.pop()
        if visited or not is_dir:
            delete_queue.append((oid, name))
            continue

        stack.append((oid, name, True, True))

        def _list_step(parent_oid=oid):
            device_id, device = _get_session_device(session_id)
            return _list_dir_with_content(device_id, device.Content(), parent_oid)
        
        children = run_in_com_thread(_list_step, timeout=30.0)
        for child in reversed(children):
            stack.append((child.object_id, child.name, child.is_dir, False))
        
    # 3. Удаляем строго по одному объекту (каждый объект имеет свой таймаут 30с)
    total_items = len(delete_queue)
    for idx, (oid, name) in enumerate(delete_queue):
        if cancel_check and cancel_check():
            raise MTPCancelledError("Delete cancelled by user")
        
        if on_progress:
            on_progress(name, idx, total_items)
        
        def _del_step(target_oid=oid):
            _, device = _get_session_device(session_id)
            _delete_single_with_content(device.Content(), target_oid)

        run_in_com_thread(_del_step, timeout=30.0)

        if on_progress:
            on_progress(name, idx + 1, total_items)


def session_rename(
    session_id: str,
    segments: List[str],
    new_name: str,
) -> None:
    def _impl() -> None:
        device_id, device = _get_session_device(session_id)
        content = device.Content()
        item = _resolve_segments_with_content(
            device_id, content, segments
        )
        _rename_with_content(
            content, item.object_id, new_name
        )

    run_in_com_thread(_impl, timeout=30.0)