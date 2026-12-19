"""
GUID-константы, PROPERTYKEY и флаги Windows Portable Devices (WPD).
"""

import comtypes

# =============================================================================
# FMTID (Format Identifiers) для WPD PROPERTYKEY
# =============================================================================

FMTID_OBJECT = "{EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C}"
FMTID_STORAGE = "{01A3057A-74D6-4E80-BEA7-DC4C212CE50A}"
FMTID_CLIENT = "{26D4979A-E643-4626-9E2B-736DC0C92FDC}"
FMTID_RESOURCE = "{E81E79BE-34F0-41BF-B53F-F1A06AE87842}"

# =============================================================================
# Типы содержимого объектов (WPD_OBJECT_CONTENT_TYPE)
# =============================================================================

WPD_CONTENT_TYPE_FOLDER = comtypes.GUID(
    "{27E2E392-A111-48E0-AB0C-E17705A05F85}"
)
WPD_CONTENT_TYPE_FUNCTIONAL_OBJECT = comtypes.GUID(
    "{99ED0160-17FF-4C44-9D98-1D7A6F941921}"
)
WPD_CONTENT_TYPE_GENERIC_FILE = comtypes.GUID(
    "{0085E0A6-8D34-45D7-BC5C-447E4DE1E5B1}"
)

# Корневой идентификатор устройства в WPD
WPD_DEVICE_OBJECT_ID = "DEVICE"

# =============================================================================
# Флаги доступа и потоков (Win32 / STGM)
# =============================================================================

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000

STGM_READ = 0x00000000
STGM_WRITE = 0x00000001
STGM_CREATE = 0x00001000

# =============================================================================
# Режимы удаления объектов WPD
# =============================================================================

PORTABLE_DEVICE_DELETE_NO_RECURSION = 0
PORTABLE_DEVICE_DELETE_WITH_RECURSION = 1


def make_property_key(wpd_api, fmtid_str: str, pid: int):
    """Создает структуру _tagpropertykey для передачи в методы WPD."""
    key = wpd_api._tagpropertykey()
    key.fmtid = comtypes.GUID(fmtid_str)
    key.pid = pid
    return key