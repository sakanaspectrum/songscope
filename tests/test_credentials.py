"""Credential Manager boundary tests: all native calls are fakes, never real IO."""

import ctypes
import gc
import json
import traceback
import unittest
from unittest.mock import Mock, patch

from songscope import credentials


_DUMMY_KEY = "dummy-test-key-密钥\x00not-a-real-secret"


def _profile(**changes):
    return {
        "provider": "测试服务",
        "model": "test-model",
        "base_url": "https://example.invalid/v1",
        "api_key": _DUMMY_KEY,
        **changes,
    }


def _encode(profile):
    return json.dumps(profile, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class _FakeAPI:
    def __init__(self, blob=None):
        self.blob = blob
        self.last_error = 0
        self.failures = {}
        self.calls = []
        self.writes = []
        self.allocations = {}
        self.freed = []
        self.reported_size = None
        self.null_blob = False
        self.null_record = False

    def _fails(self, operation):
        failure = self.failures.get(operation)
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            self.last_error = failure
            return True
        return False

    def CredWriteW(self, pointer, flags):
        self.calls.append(("write", flags))
        # Force collection while the caller must still own the structure/blob.
        gc.collect()
        record = ctypes.cast(pointer, credentials._PCREDENTIALW).contents
        self.writes.append({
            "target": record.TargetName,
            "type": record.Type,
            "persist": record.Persist,
            "flags": record.Flags,
            "size": record.CredentialBlobSize,
            "blob": ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize),
            "comment": record.Comment,
            "last_written": (record.LastWritten.dwLowDateTime, record.LastWritten.dwHighDateTime),
            "attribute_count": record.AttributeCount,
            "attributes": bool(record.Attributes),
            "alias": record.TargetAlias,
            "username": record.UserName,
        })
        if self._fails("write"):
            return 0
        self.blob = self.writes[-1]["blob"]
        return 1

    def CredReadW(self, target, kind, flags, output):
        self.calls.append(("read", target, kind, flags))
        if self._fails("read"):
            return 0
        if self.blob is None:
            self.last_error = 1168
            return 0
        if self.null_record:
            return 1
        buffer = (ctypes.c_ubyte * len(self.blob)).from_buffer_copy(self.blob)
        record = credentials._CREDENTIALW(
            CredentialBlobSize=len(self.blob) if self.reported_size is None else self.reported_size,
            CredentialBlob=None if self.null_blob else ctypes.cast(buffer, credentials._LPBYTE),
        )
        pointer = ctypes.pointer(record)
        self.allocations[ctypes.addressof(record)] = (record, buffer)
        ctypes.cast(output, ctypes.POINTER(credentials._PCREDENTIALW))[0] = pointer
        return 1

    def CredFree(self, pointer):
        address = ctypes.addressof(ctypes.cast(pointer, credentials._PCREDENTIALW).contents)
        record, buffer = self.allocations.pop(address)
        self.freed.append(address)
        # Poison native storage: callers must have copied bytes before freeing.
        ctypes.memset(buffer, 0, len(buffer))
        record.CredentialBlob = None
        record.CredentialBlobSize = 0
        gc.collect()

    def CredDeleteW(self, target, kind, flags):
        self.calls.append(("delete", target, kind, flags))
        if self._fails("delete"):
            return 0
        if self.blob is None:
            self.last_error = 1168
            return 0
        self.blob = None
        return 1


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.api = _FakeAPI()
        for patcher in (
            patch.object(credentials.sys, "platform", "win32"),
            # Safety barrier even if implementation accidentally bypasses the helper.
            patch.object(ctypes, "WinDLL", side_effect=AssertionError("Real native IO forbidden"), create=True),
            patch.object(credentials, "_get_native_api", return_value=self.api),
            patch.object(ctypes, "get_last_error", side_effect=lambda: self.api.last_error, create=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_safe_error(self, operation, message):
        try:
            operation()
        except RuntimeError as error:
            self.assertEqual(str(error), message)
            rendered = "".join(traceback.format_exception(type(error), error, error.__traceback__))
            self.assertNotIn(_DUMMY_KEY, rendered)
            self.assertNotIn("native-sensitive-detail", rendered)
            self.assertIsNone(error.__cause__)
            return
        self.fail("Expected a sanitized RuntimeError")

    def test_roundtrip_utf8_and_pointer_lifetime(self):
        profile = _profile()
        self.assertIsNone(credentials.save_profile(profile))
        self.assertEqual(self.api.writes, [{
            "target": "SongScope/cloud-profile/v1", "type": 1, "persist": 2,
            "flags": 0, "size": len(_encode(profile)), "blob": _encode(profile),
            "comment": None, "last_written": (0, 0), "attribute_count": 0,
            "attributes": False, "alias": None, "username": None,
        }])
        self.assertEqual(credentials.load_profile(), profile)
        self.assertEqual(self.api.calls, [
            ("write", 0), ("read", "SongScope/cloud-profile/v1", 1, 0),
        ])
        self.assertEqual(len(self.api.freed), 1)
        self.assertFalse(self.api.allocations)
        self.assertEqual(profile, _profile())

    def test_new_binding_reads_persisted_bytes_and_save_replaces_profile(self):
        credentials.save_profile(_profile())
        new_api = _FakeAPI(self.api.blob)
        with patch.object(credentials, "_get_native_api", return_value=new_api):
            self.assertEqual(credentials.load_profile(), _profile())
            updated = _profile(provider="other", api_key="another-dummy-key")
            credentials.save_profile(updated)
            self.assertEqual(credentials.load_profile(), updated)
        self.assertEqual(len(new_api.freed), 2)
        self.assertFalse(new_api.allocations)

    def test_missing_profile_and_repeated_delete(self):
        self.assertIsNone(credentials.load_profile())
        self.assertIsNone(credentials.delete_profile())
        self.assertIsNone(credentials.delete_profile())
        self.assertEqual(self.api.calls, [
            ("read", "SongScope/cloud-profile/v1", 1, 0),
            ("delete", "SongScope/cloud-profile/v1", 1, 0),
            ("delete", "SongScope/cloud-profile/v1", 1, 0),
        ])
        self.assertFalse(self.api.freed)

    def test_delete_existing_profile(self):
        credentials.save_profile(_profile())
        self.assertIsNone(credentials.delete_profile())
        self.assertIsNone(credentials.load_profile())
        self.assertIsNone(self.api.blob)

    def test_native_false_results_are_sanitized(self):
        for operation, call, message in (
            ("read", credentials.load_profile, "读取已保存的凭据失败。"),
            ("write", lambda: credentials.save_profile(_profile()), "保存凭据失败。"),
            ("delete", credentials.delete_profile, "删除已保存的凭据失败。"),
        ):
            for code in (5, 87, 1312):
                with self.subTest(operation=operation, code=code):
                    self.api.failures = {operation: code}
                    self.assert_safe_error(call, message)
        self.assertFalse(self.api.allocations)

    def test_not_found_is_not_success_for_write(self):
        self.api.failures["write"] = 1168
        self.assert_safe_error(lambda: credentials.save_profile(_profile()), "保存凭据失败。")

    def test_native_exceptions_never_disclose_details(self):
        for operation, call, message in (
            ("read", credentials.load_profile, "读取已保存的凭据失败。"),
            ("write", lambda: credentials.save_profile(_profile()), "保存凭据失败。"),
            ("delete", credentials.delete_profile, "删除已保存的凭据失败。"),
        ):
            for error_type in (OSError, ctypes.ArgumentError, RuntimeError):
                with self.subTest(operation=operation, error_type=error_type):
                    self.api.failures = {operation: error_type("native-sensitive-detail " + _DUMMY_KEY)}
                    self.assert_safe_error(call, message)

    def test_corrupt_payloads_are_rejected_and_freed(self):
        cases = [
            b"", b"\xff", b"{broken", _encode(_DUMMY_KEY), b"null", b"[]", b"42",
            _encode({}), _encode({key: value for key, value in _profile().items() if key != "api_key"}),
            _encode(_profile(extra="unexpected")),
            b"\xef\xbb\xbf" + _encode(_profile()), _encode(_profile()) + b" trailing",
            b"[" * 1200 + b"]" * 1200,
        ]
        for field in ("provider", "model", "base_url", "api_key"):
            for value in (None, 123, True, [], {}):
                cases.append(_encode(_profile(**{field: value})))
        for index, payload in enumerate(cases):
            with self.subTest(case=index):
                self.api.blob = payload
                freed_before = len(self.api.freed)
                self.assert_safe_error(credentials.load_profile, "读取已保存的凭据失败。")
                self.assertEqual(len(self.api.freed), freed_before + 1)
                self.assertFalse(self.api.allocations)

    def test_read_size_checked_before_memory_access(self):
        self.api.blob = _encode(_profile())
        for size in (0, 2561, 0xFFFFFFFF):
            with self.subTest(size=size):
                self.api.reported_size = size
                freed_before = len(self.api.freed)
                with patch.object(ctypes, "string_at") as read_memory:
                    self.assert_safe_error(credentials.load_profile, "读取已保存的凭据失败。")
                read_memory.assert_not_called()
                self.assertEqual(len(self.api.freed), freed_before + 1)
                self.assertFalse(self.api.allocations)

    def test_null_blob_is_rejected_and_freed(self):
        self.api.blob = _encode(_profile())
        self.api.null_blob = True
        with patch.object(ctypes, "string_at") as read_memory:
            self.assert_safe_error(credentials.load_profile, "读取已保存的凭据失败。")
        read_memory.assert_not_called()
        self.assertEqual(len(self.api.freed), 1)
        self.assertFalse(self.api.allocations)

    def test_null_record_is_rejected_without_free(self):
        self.api.blob = _encode(_profile())
        self.api.null_record = True
        self.assert_safe_error(credentials.load_profile, "读取已保存的凭据失败。")
        self.assertFalse(self.api.freed)

    def test_failed_read_with_an_allocation_still_frees(self):
        self.api.blob = _encode(_profile())
        original_read = self.api.CredReadW
        for code in (5, 1168):
            with self.subTest(code=code):
                def failing_read(*args):
                    original_read(*args)
                    self.api.last_error = code
                    return 0

                freed_before = len(self.api.freed)
                with patch.object(self.api, "CredReadW", side_effect=failing_read):
                    if code == 1168:
                        self.assertIsNone(credentials.load_profile())
                    else:
                        self.assert_safe_error(credentials.load_profile, "读取已保存的凭据失败。")
                self.assertEqual(len(self.api.freed), freed_before + 1)
                self.assertFalse(self.api.allocations)

    def test_exception_after_allocation_still_frees(self):
        self.api.blob = _encode(_profile())
        original_read = self.api.CredReadW

        def raising_read(*args):
            original_read(*args)
            raise OSError("native-sensitive-detail " + _DUMMY_KEY)

        with patch.object(self.api, "CredReadW", side_effect=raising_read):
            self.assert_safe_error(credentials.load_profile, "读取已保存的凭据失败。")
        self.assertEqual(len(self.api.freed), 1)
        self.assertFalse(self.api.allocations)

    def test_copy_failure_still_frees(self):
        self.api.blob = _encode(_profile())
        with patch.object(ctypes, "string_at", side_effect=OSError("native-sensitive-detail " + _DUMMY_KEY)):
            self.assert_safe_error(credentials.load_profile, "读取已保存的凭据失败。")
        self.assertEqual(len(self.api.freed), 1)
        self.assertFalse(self.api.allocations)

    def test_exact_platform_limit_roundtrips(self):
        profile = _profile(api_key="")
        profile["api_key"] = "x" * (2560 - len(_encode(profile)))
        self.assertEqual(len(_encode(profile)), 2560)
        credentials.save_profile(profile)
        self.assertEqual(credentials.load_profile(), profile)
        self.assertEqual(self.api.writes[0]["size"], 2560)

    def test_oversized_save_fails_without_truncation_or_native_write(self):
        credentials.save_profile(_profile())
        original_blob = self.api.blob
        for key in ("x" * 2561, "密" * 900):
            with self.subTest(multibyte=key.startswith("密")):
                profile = _profile(api_key=key)
                if key.startswith("密"):
                    self.assertLess(len(_encode(profile).decode("utf-8")), 2560)
                self.assertGreater(len(_encode(profile)), 2560)
                self.assert_safe_error(lambda: credentials.save_profile(profile), "凭据数据过大，无法安全保存。")
                self.assertEqual(self.api.blob, original_blob)
                self.assertEqual(len(self.api.writes), 1)

    def test_unencodable_string_save_is_sanitized(self):
        self.assert_safe_error(
            lambda: credentials.save_profile(_profile(api_key=_DUMMY_KEY + "\ud800")),
            "保存凭据失败。",
        )
        self.assertFalse(self.api.writes)


class NativeBindingTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(ctypes, "WinDLL", create=True)
        self.loader = patcher.start()
        self.addCleanup(patcher.stop)

    def test_availability_only_depends_on_platform(self):
        for platform, expected in (("win32", True), ("linux", False), ("darwin", False), ("cygwin", False)):
            with self.subTest(platform=platform), patch.object(credentials.sys, "platform", platform):
                self.assertIs(credentials.available(), expected)
        self.loader.assert_not_called()

    def test_non_windows_operations_fail_without_binding(self):
        for platform in ("linux", "darwin"):
            with patch.object(credentials.sys, "platform", platform):
                for operation in (credentials.load_profile, lambda: credentials.save_profile(_profile()), credentials.delete_profile):
                    with self.subTest(platform=platform, operation=operation):
                        with self.assertRaisesRegex(RuntimeError, "^当前系统不支持安全保存凭据。$"):
                            operation()
        self.loader.assert_not_called()

    def test_binding_uses_exact_signatures_and_last_error(self):
        with patch.object(credentials.sys, "platform", "win32"):
            api = credentials._get_native_api()
        self.loader.assert_called_once_with("Advapi32.dll", use_last_error=True)
        self.assertIs(api, self.loader.return_value)
        self.assertEqual(api.CredWriteW.argtypes, [credentials._PCREDENTIALW, ctypes.c_uint32])
        self.assertEqual(api.CredReadW.argtypes, [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(credentials._PCREDENTIALW),
        ])
        self.assertEqual(api.CredDeleteW.argtypes, [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32])
        for name in ("CredWriteW", "CredReadW", "CredDeleteW"):
            function = getattr(api, name)
            self.assertIs(function.restype, ctypes.c_int32)
            function.assert_not_called()
        self.assertEqual(api.CredFree.argtypes, [ctypes.c_void_p])
        self.assertIsNone(api.CredFree.restype)
        api.CredFree.assert_not_called()

    def test_win32_structure_layout(self):
        self.assertEqual(ctypes.sizeof(credentials._FILETIME), 8)
        self.assertEqual(credentials._FILETIME.dwHighDateTime.offset, 4)
        is_64_bit = ctypes.sizeof(ctypes.c_void_p) == 8
        offsets = (
            [0, 4, 8, 16, 24, 32, 40, 48, 52, 56, 64, 72]
            if is_64_bit else [0, 4, 8, 12, 16, 24, 28, 32, 36, 40, 44, 48]
        )
        self.assertEqual(ctypes.sizeof(credentials._CREDENTIALW), 80 if is_64_bit else 52)
        for (field, _), offset in zip(credentials._CREDENTIALW._fields_, offsets):
            self.assertEqual(getattr(credentials._CREDENTIALW, field).offset, offset, field)
        self.assertEqual(ctypes.sizeof(credentials._CREDENTIAL_ATTRIBUTEW), 24 if is_64_bit else 16)

    def test_binding_failures_are_sanitized_for_every_operation(self):
        self.loader.side_effect = OSError("native-sensitive-detail " + _DUMMY_KEY)
        with patch.object(credentials.sys, "platform", "win32"):
            for operation in (credentials.load_profile, lambda: credentials.save_profile(_profile()), credentials.delete_profile):
                with self.subTest(operation=operation):
                    try:
                        operation()
                    except RuntimeError as error:
                        self.assertEqual(str(error), "无法访问系统凭据存储。")
                        rendered = "".join(traceback.format_exception(type(error), error, error.__traceback__))
                        self.assertNotIn(_DUMMY_KEY, rendered)
                        self.assertNotIn("native-sensitive-detail", rendered)
                    else:
                        self.fail("Expected a sanitized binding error")

    def test_missing_native_symbol_is_sanitized(self):
        self.loader.return_value = Mock(spec=[])
        with patch.object(credentials.sys, "platform", "win32"):
            with self.assertRaisesRegex(RuntimeError, "^无法访问系统凭据存储。$"):
                credentials._get_native_api()


if __name__ == "__main__":
    unittest.main()
