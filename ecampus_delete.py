import ctypes as C
from uuid import UUID


GUID = C.c_ubyte * 16
HRESULT = C.c_long
POINTER = C.c_void_p


def guid(text):
    return GUID.from_buffer_copy(UUID(text).bytes_le)


def check(result):
    if result < 0:
        raise RuntimeError(f'Windows에서 휴지통으로 옮기지 못했습니다. (0x{result & 0xffffffff:08X})')


def call(interface, slot, result, types=(), *args):
    table = C.cast(interface, C.POINTER(C.POINTER(POINTER)))[0]
    method = C.WINFUNCTYPE(result, POINTER, *types)(table[slot])
    return method(interface, *args)


def recycle_paths(paths):
    paths = tuple(path for path in paths if path.exists())
    if not paths:
        return
    drive_type = C.windll.kernel32.GetDriveTypeW
    drive_type.argtypes = [C.c_wchar_p]
    if any(not path.is_absolute() or drive_type(path.anchor) != 3 for path in paths):
        raise RuntimeError('Windows 휴지통을 사용할 수 있는 로컬 드라이브의 파일만 삭제할 수 있습니다.')

    ole = C.windll.ole32
    shell = C.windll.shell32
    ole.CoInitializeEx.argtypes = [POINTER, C.c_ulong]
    ole.CoInitializeEx.restype = HRESULT
    ole.CoCreateInstance.argtypes = [C.POINTER(GUID), POINTER, C.c_ulong, C.POINTER(GUID), C.POINTER(POINTER)]
    ole.CoCreateInstance.restype = HRESULT
    shell.SHCreateItemFromParsingName.argtypes = [C.c_wchar_p, POINTER, C.POINTER(GUID), C.POINTER(POINTER)]
    shell.SHCreateItemFromParsingName.restype = HRESULT

    check(ole.CoInitializeEx(None, 2))  # COINIT_APARTMENTTHREADED
    operation = POINTER()
    try:
        file_operation_class = guid('3AD05575-8857-4850-9277-11B85BDB8E09')
        file_operation_interface = guid('947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8')
        shell_item_interface = guid('43826D1E-E718-42EE-BC55-A1E261C37BFE')
        check(ole.CoCreateInstance(C.byref(file_operation_class), None, 1,
                                   C.byref(file_operation_interface), C.byref(operation)))
        # FOFX_RECYCLEONDELETE | FOF_ALLOWUNDO | FOF_NOERRORUI | FOF_SILENT
        check(call(operation, 5, HRESULT, (C.c_ulong,), 0x80000 | 0x40 | 0x400 | 0x4))
        for path in paths:
            item = POINTER()
            check(shell.SHCreateItemFromParsingName(str(path), None, C.byref(shell_item_interface), C.byref(item)))
            try:
                check(call(operation, 18, HRESULT, (POINTER, POINTER), item, None))  # DeleteItem
            finally:
                call(item, 2, C.c_ulong)
        check(call(operation, 21, HRESULT))  # PerformOperations
        aborted = C.c_int()
        check(call(operation, 22, HRESULT, (C.POINTER(C.c_int),), C.byref(aborted)))
        if aborted.value or any(path.exists() for path in paths):
            raise RuntimeError('일부 항목을 휴지통으로 옮기지 못했습니다. 파일을 닫고 다시 시도해 주세요.')
    finally:
        if operation:
            call(operation, 2, C.c_ulong)
        ole.CoUninitialize()
