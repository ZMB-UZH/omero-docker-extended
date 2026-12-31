#!/usr/bin/env python
# -*- coding: utf-8 -*-
import hashlib
import logging
import math
import os
import re
import shutil
from concurrent.futures import CancelledError
import tempfile
import uuid
from contextlib import suppress
from pathlib import Path, PurePosixPath, PureWindowsPath

import omero.rtypes
from omero import scripts
from omero.gateway import BlitzGateway
from omero.rtypes import rstring
from omero_plugin_common import process_utils
from omero_plugin_common.env_utils import (
    ENV_FILE_OMEROSERVER,
    get_env,
)
from omero_plugin_common.logging_utils import summarize_process_output

logger = logging.getLogger(__name__)

IMARISCONVERT_INSTALL_DIR = "/opt/omero/imarisconvert"
BIOFORMATS_SUBDIR = "bioformats"
BIOFORMATS_ARTIFACTS_SUBDIR = os.path.join("artifacts", BIOFORMATS_SUBDIR)
BIOFORMATS_JAR_NAME = "bioformats_package.jar"
BIOFORMATS_MIN_SIZE_BYTES = 10_000_000
DEFAULT_TIMEOUT_SECONDS = 600
EXPORT_READ_CHUNK_BYTES = 1024 * 1024
_PRIVATE_FILE_MODE = 0o600
_CONFIG_MANAGED_DIR = "omero.managed.dir"
_CONFIG_MANAGED_DIR_ENV = "CONFIG_omero_managed_dir"
_CONFIG_IMS_EXPORT_DIR = "omero.ims.export.dir"
_OME_TIFF_TOO_LARGE_RE = re.compile(
    r"Image:(?P<image_id>\d+) is too large for export "
    r"\(sizeX=(?P<size_x>\d+), sizeY=(?P<size_y>\d+)\)"
)
_OME_TIFF_TOO_LARGE_PUBLIC_PREFIX = (
    "Selected Image OME-TIFF export is unsupported for large/pyramidal Image"
)
subprocess = process_utils


def _existing_regular_path(path):
    """Return existing regular path.

    Inputs: `path` path. Output: `Path` or path text.
    """
    try:
        path_text = os.fspath(path)
    except TypeError:
        return None
    if isinstance(path_text, bytes):
        return None
    if not path_text or "\x00" in path_text:
        return None
    candidate = Path(path_text)
    try:
        return candidate if candidate.is_file() else None
    except OSError:
        return None


def _export_root_from_value(source, value):
    """Return export root from a trusted OMERO config value.

    Inputs: `source`, `value`. Output: resolved export root string or None.
    """
    try:
        export_root = str(value or "").strip()
    except Exception:
        raise RuntimeError(f"{source} is invalid.") from None
    if not export_root:
        return None
    if "\x00" in export_root:
        raise RuntimeError(f"{source} contains invalid characters.")
    if not os.path.isabs(export_root):
        raise RuntimeError(f"{source} must be an absolute path.")
    try:
        return str(Path(export_root).resolve(strict=False))
    except OSError as exc:
        raise RuntimeError(f"{source} could not be resolved.") from exc


def _get_export_root(conn):
    """Return export root from trusted server runtime configuration.

    Inputs: `conn` OMERO gateway connection. Output: export root string. Raises:
    RuntimeError when startup did not provide a valid export root.
    """
    env_export_root = _export_root_from_value(
        "OMERO_IMS_EXPORT_DIR", os.environ.get("OMERO_IMS_EXPORT_DIR")
    )
    if env_export_root is not None:
        return env_export_root

    try:
        config_service = conn.c.sf.getConfigService()
    except Exception as exc:
        raise RuntimeError("OMERO IMS export configuration lookup failed.") from exc
    if config_service is None:
        raise RuntimeError("OMERO IMS export configuration service is unavailable.")
    try:
        configured_export_root = config_service.getConfigValue(_CONFIG_IMS_EXPORT_DIR)
    except Exception as exc:
        raise RuntimeError("OMERO IMS export directory lookup failed.") from exc
    export_root = _export_root_from_value(
        _CONFIG_IMS_EXPORT_DIR, configured_export_root
    )
    if export_root is None:
        raise RuntimeError(
            "OMERO IMS export directory is not configured. Set OMERO_IMS_EXPORT_DIR "
            "in env/omeroserver.env so startup can expose it to script subprocesses."
        )
    return export_root


def get_export_root(conn):
    """Return export root from trusted server runtime configuration.

    Inputs: OMERO connection. Output: configured export root path.
    """
    return _get_export_root(conn)


def _safe_filename(name, fallback="image"):
    """Return safe filename.

    Inputs: `name`, `fallback`. Output: `name`.
    """
    if name is None:
        name = ""
    name = str(name)
    name = name.replace("\x00", "")
    name = name.strip()
    if not name:
        name = fallback
    # Replace path separators and other risky chars.
    name = name.replace(os.sep, "_")
    if os.altsep:
        name = name.replace(os.altsep, "_")
    # Keep a conservative whitelist.
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    # Limit length to avoid filesystem/path issues.
    if len(name) > 200:
        name = name[:200].rstrip()
    if not name:
        name = fallback
    return name


def safe_filename(name, fallback="image"):
    """Return a filesystem-safe export filename.

    Inputs: candidate name and fallback. Output: safe filename string.
    """
    return _safe_filename(name, fallback=fallback)


def _ensure_bioformats_jar(install_dir):
    """Ensure the bioformats jar.

    Inputs: `install_dir`. Output: `jar_path`.
    """
    jar_dir = os.path.join(install_dir, BIOFORMATS_SUBDIR)
    jar_path = os.path.join(jar_dir, BIOFORMATS_JAR_NAME)
    cache_dir = os.path.join(install_dir, BIOFORMATS_ARTIFACTS_SUBDIR)
    cache_path = os.path.join(cache_dir, BIOFORMATS_JAR_NAME)
    cache_sha256_path = cache_path + ".sha256"
    expected_sha256 = _read_expected_sha256(cache_sha256_path)

    if _is_valid_bioformats_jar(jar_path, expected_sha256=expected_sha256):
        if not _is_valid_bioformats_jar(
            cache_path, expected_sha256=expected_sha256
        ) and _copy_bioformats_jar(
            jar_path,
            cache_path,
            expected_sha256=_sha256_file(jar_path),
            file_mode=_PRIVATE_FILE_MODE,
            description="cached Bio-Formats jar",
        ):
            _write_expected_sha256(cache_sha256_path, _sha256_file(jar_path))
        return jar_path

    if _is_valid_bioformats_jar(cache_path, expected_sha256=expected_sha256):
        os.makedirs(jar_dir, exist_ok=True)
        restored_sha256 = expected_sha256 or _sha256_file(cache_path)
        if _copy_bioformats_jar(
            cache_path,
            jar_path,
            expected_sha256=restored_sha256,
            file_mode=_PRIVATE_FILE_MODE,
            description="restored Bio-Formats jar",
        ):
            print(f"Restored Bio-Formats jar from local cache: {cache_path}")
            return jar_path

    bf_version = get_env("BIOFORMATS_VERSION", env_file=ENV_FILE_OMEROSERVER)
    bf_url = (
        f"https://downloads.openmicroscopy.org/bio-formats/{bf_version}/"
        f"artifacts/{BIOFORMATS_JAR_NAME}"
    )
    print(f"ERROR: Missing Bio-Formats jar at: {jar_path}")
    print(
        "ERROR: Refusing runtime network download for security reasons. "
        "Install or repair ImarisConvert via startup/51-install-imarisconvert.sh so the pinned jar "
        "and its internal repair copy are auto-provisioned during startup."
    )
    print(f"ERROR: Expected local cache path: {cache_path}")
    print(f"ERROR: Expected Bio-Formats source URL during build time: {bf_url}")
    return None


def _read_expected_sha256(path):
    """Read the expected sha256.

    Inputs: `path` path. Output: `token`.
    """
    checksum_path = _existing_regular_path(path)
    if checksum_path is None:
        return None
    try:
        with checksum_path.open("r", encoding="ascii") as handle:
            token = handle.read().strip().split()[0].lower()
    except (OSError, IndexError, UnicodeDecodeError):
        return None

    if re.fullmatch(r"[0-9a-f]{64}", token):
        return token
    return None


def _write_expected_sha256(path, sha256_value):
    """Write the expected sha256.

    Inputs: `path` path, `sha256_value`. Output: `bool`.
    """
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="ascii") as handle:
            handle.write(f"{sha256_value}  {BIOFORMATS_JAR_NAME}\n")
        os.chmod(tmp_path, _PRIVATE_FILE_MODE)
        os.replace(tmp_path, path)
        return True
    except OSError as exc:
        print(f"WARNING: Failed to write Bio-Formats checksum file {path}: {exc}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError as cleanup_exc:
            logger.debug(
                "Suppressed non-fatal exception in IMS_Export.py", exc_info=cleanup_exc
            )
        return False


def _sha256_file(path):
    """Return the sha256 file.

    Inputs: `path` path. Output: `hexdigest` result. Raises: FileNotFoundError when validation
    or the called operation fails.
    """
    source_path = _existing_regular_path(path)
    if source_path is None:
        raise FileNotFoundError(path)
    digest = hashlib.sha256()
    with source_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_valid_bioformats_jar(path, expected_sha256=None):
    """Return whether valid bioformats jar.

    Inputs: `path`, `expected_sha256`. Output: bool.
    """
    if not os.path.exists(path):
        return False

    try:
        if os.path.getsize(path) < BIOFORMATS_MIN_SIZE_BYTES:
            return False
        if expected_sha256 is not None and _sha256_file(path) != expected_sha256:
            return False
    except OSError:
        return False

    return True


def _copy_bioformats_jar(
    source_path, destination_path, expected_sha256, file_mode, description
):
    """Copy the bioformats jar.

    Inputs: `source_path`, `destination_path`, `expected_sha256`, `file_mode`,
    `description`. Output: `bool`.
    """
    tmp_path = destination_path + ".tmp"
    try:
        os.makedirs(os.path.dirname(destination_path), exist_ok=True)
        shutil.copyfile(source_path, tmp_path)
        if _sha256_file(tmp_path) != expected_sha256:
            print(
                f"ERROR: Integrity check failed while preparing {description}: {destination_path}"
            )
            os.remove(tmp_path)
            return False
        os.chmod(tmp_path, file_mode)
        os.replace(tmp_path, destination_path)
        return True
    except OSError as exc:
        print(f"ERROR: Failed to install {description} at {destination_path}: {exc}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError as cleanup_exc:
            logger.debug(
                "Suppressed non-fatal exception in IMS_Export.py", exc_info=cleanup_exc
            )
        return False


def _micrometers(pixels, axis):
    """Read one positive physical length. Pixel counts are not a calibration.

    Inputs: pixels and axis. Output: micrometers or no usable length.
    """
    try:
        length = getattr(pixels, "getPhysicalSize" + axis)()
        if length is None:
            return None
        if hasattr(length, "getUnit"):
            from omero.model import LengthI
            from omero.model.enums import UnitsLength

            length = LengthI(length, UnitsLength.MICROMETER)
        value = float(length.getValue())
        return value if math.isfinite(value) and value > 0 else None
    except Exception:
        # OMERO raises for non-convertible units, e.g. PIXEL and REFERENCEFRAME.
        logger.debug(
            "No physical calibration available for axis %s", axis, exc_info=True
        )
        return None


def _get_voxel_size_from_image(image):
    """Return each measured axis in micrometers; never synthesize missing scales.

    Inputs: image wrapper. Output: calibrated axis sizes when available.
    """
    try:
        pixels = image.getPrimaryPixels()
    except Exception:
        return None, None, None
    return tuple(_micrometers(pixels, axis) for axis in "XYZ")


def _managed_repository_root_from_value(source, value):
    """A managed repository root from a configured value.

    Inputs: `source`, `value` input value. Output: `resolve` result.
    """
    try:
        managed_root = str(value or "").strip()
    except Exception:
        print(f"Error reading {source}: value is invalid")
        return None
    if not managed_root:
        print(f"Error reading {source}: value is empty")
        return None
    if "\x00" in managed_root:
        print(f"Error reading {source}: value contains invalid characters")
        return None
    path_class = _path_class_for_server_path(managed_root)
    if path_class is None:
        print(f"Error reading {source}: value must be absolute")
        return None
    if path_class is PurePosixPath and os.name != "nt":
        path_class = Path
    try:
        root_path = path_class(managed_root)
        if isinstance(root_path, Path):
            return root_path.resolve(strict=False)
        return root_path
    except OSError:
        print(f"Error reading {source}: value could not be resolved")
        return None


def _path_class_for_server_path(path_text):
    """Return the path class that matches an OMERO server path string.

    Inputs: `path_text`. Output: pathlib path class or None.
    """
    if re.match(r"^[A-Za-z]:[\\/]", path_text) or path_text.startswith("\\\\"):
        return PureWindowsPath
    if path_text.startswith("/"):
        return PurePosixPath
    return None


def _safe_relative_path_parts(value, allow_empty):
    """Return safe relative path parts split across Windows and POSIX separators.

    Inputs: `value`, `allow_empty`. Output: list of parts or None.
    """
    text = str(value or "").strip().strip("/\\")
    if "\x00" in text:
        print("Error getting original file path: value contains invalid characters")
        return None
    if not text:
        return [] if allow_empty else None
    parts = [part for part in re.split(r"[\\/]+", text) if part]
    if any(part in {"", ".", ".."} for part in parts):
        print("Error getting original file path: managed file path is invalid")
        return None
    if any(re.match(r"^[A-Za-z]:$", part) for part in parts):
        print("Error getting original file path: managed file path is invalid")
        return None
    return parts


def _get_managed_repository_root(conn):
    """Return the configured OMERO managed repository root.

    Inputs: `conn` OMERO gateway connection. Output:
    `_managed_repository_root_from_value` result.
    """
    if _CONFIG_MANAGED_DIR_ENV in os.environ:
        return _managed_repository_root_from_value(
            _CONFIG_MANAGED_DIR_ENV,
            os.environ.get(_CONFIG_MANAGED_DIR_ENV),
        )

    try:
        config_service = conn.c.sf.getConfigService()
    except Exception:
        print("Error getting original file path: OMERO config service lookup failed")
        return None
    if config_service is None:
        print("Error getting original file path: OMERO config service is unavailable")
        return None
    try:
        managed_root = config_service.getConfigValue(_CONFIG_MANAGED_DIR)
    except Exception:
        print(f"Error reading {_CONFIG_MANAGED_DIR}: lookup failed")
        return None
    return _managed_repository_root_from_value(_CONFIG_MANAGED_DIR, managed_root)


def _managed_original_file_path(managed_root, file_path, file_name):
    """Return the managed original file path.

    Inputs: `managed_root`, `file_path` file path, `file_name`. Output: `str`.
    """
    if _path_class_for_server_path(str(file_path or "").strip()) is not None:
        print("Error getting original file path: absolute path escapes repository")
        return None
    relative_dir_parts = _safe_relative_path_parts(file_path, allow_empty=True)
    relative_name_parts = _safe_relative_path_parts(file_name, allow_empty=False)
    if relative_dir_parts is None or relative_name_parts is None:
        return None
    if len(relative_name_parts) != 1:
        print("Error getting original file path: file name is invalid")
        return None
    candidate = managed_root
    for part in [*relative_dir_parts, relative_name_parts[0]]:
        candidate = candidate / part
    try:
        candidate.relative_to(managed_root)
    except ValueError:
        print("Error getting original file path: managed file path escapes repository")
        return None
    return str(candidate)


def _absolute_original_file_path(managed_root, file_path, file_name):
    """Return an absolute OriginalFile path inside the managed repository.

    Inputs: `managed_root`, `file_path`, `file_name`. Output: `str` result or None.
    """
    path_text = str(file_path or "").strip()
    name_text = str(file_name or "").strip().strip("/\\")
    if "\x00" in path_text or "\x00" in name_text:
        print("Error getting original file path: value contains invalid characters")
        return None
    path_class = _path_class_for_server_path(path_text)
    if path_class is None:
        return None
    name_parts = _safe_relative_path_parts(name_text, allow_empty=True)
    if name_parts is None:
        return None
    if len(name_parts) > 1:
        print("Error getting original file path: file name is invalid")
        return None
    if path_class is PurePosixPath and os.name != "nt":
        path_class = Path
    candidate = path_class(path_text)
    if name_parts:
        candidate = candidate / name_parts[0]
    try:
        if isinstance(candidate, Path):
            candidate = candidate.resolve(strict=False)
    except OSError:
        print("Error getting original file path: absolute path could not be resolved")
        return None
    try:
        candidate.relative_to(managed_root)
    except (TypeError, ValueError):
        print("Error getting original file path: absolute path escapes repository")
        return None
    return str(candidate)


def get_original_file_path(conn, image):
    """Return original file path.

    Inputs: `conn` OMERO gateway connection, `image`. Output:
    `_managed_original_file_path` result.
    """
    try:
        fileset = image.getFileset()
        if not fileset:
            return None
        # The converter defaults to the first series. Ask OMERO to materialize
        # the selected image if a direct input would be ambiguous.
        files = iter(fileset.listFiles())
        original_file = next(files, None)
        if original_file is None or next(files, None) is not None:
            return None
        get_series = getattr(image, "getSeries", None)
        if get_series is not None and get_series() not in (0, None):
            return None
        managed_root = _get_managed_repository_root(conn)
        if managed_root is None:
            return None
        absolute_path = _absolute_original_file_path(
            managed_root,
            original_file.getPath(),
            original_file.getName(),
        )
        if absolute_path:
            return absolute_path
        return _managed_original_file_path(
            managed_root,
            original_file.getPath(),
            original_file.getName(),
        )
    except Exception:
        print("Error getting original file path: lookup failed")
        return None


class MissingVoxelCalibration(ValueError):
    """The converter found no complete XYZ calibration in OMERO or the source."""


def convert_to_ims(image, input_file, output_file):
    """Inputs: OMERO image and source/output paths. Output: conversion status.

    Raise MissingVoxelCalibration only when the converter itself confirms
    that the supplied scales plus the source metadata are insufficient.
    """
    try:
        # Prefer the binary installed by startup/51-install-imarisconvert.sh
        converter = shutil.which("imarisconvert")
        if converter and os.path.exists(converter):
            # IMPORTANT: /usr/local/bin/imarisconvert may be a symlink or wrapper.
            # Resolve to the real binary so ImarisConvertBioformats can find its runtime files.
            converter_path = os.path.realpath(converter)
        else:
            converter_path = os.path.join(
                IMARISCONVERT_INSTALL_DIR, "ImarisConvertBioformats"
            )

        if not os.path.exists(converter_path):
            print(f"ERROR: ImarisConvertBioformats not found at: {converter_path}")
            return False

        # Ensure Bio-Formats jar exists at the location expected by ImarisConvertBioformats.
        jar_path = _ensure_bioformats_jar(IMARISCONVERT_INSTALL_DIR)
        if not jar_path:
            print("ERROR: Bio-Formats jar could not be ensured. Aborting conversion.")
            return False

        # The converter reads each unspecified axis from the source file.
        cmd = [converter_path, "-i", input_file, "-o", output_file]
        for axis, value in zip("xyz", _get_voxel_size_from_image(image)):
            if value is not None:
                cmd.extend([f"-vs{axis}", str(value)])

        print(f"Running: {' '.join(cmd)}")

        # Ensure shared libraries can be found.
        env = os.environ.copy()
        ld_parts = []
        if env.get("LD_LIBRARY_PATH"):
            ld_parts.append(env["LD_LIBRARY_PATH"])
        ld_parts.append(IMARISCONVERT_INSTALL_DIR)
        env["LD_LIBRARY_PATH"] = ":".join([p for p in ld_parts if p])

        # Force Bio-Formats onto the Java classpath (covers launchers that rely on CLASSPATH).
        # Preserve any existing CLASSPATH by appending.
        if env.get("CLASSPATH"):
            env["CLASSPATH"] = jar_path + os.pathsep + env["CLASSPATH"]
        else:
            env["CLASSPATH"] = jar_path

        # Run from the REAL binary directory (not /usr/local/bin) to match any internal
        # "find files relative to executable" logic.
        converter_dir = os.path.dirname(converter_path)

        result = process_utils.run(
            cmd,
            timeout=DEFAULT_TIMEOUT_SECONDS,
            env=env,
            cwd=converter_dir,
        )

        if result.returncode != 0:
            print("Conversion failed!")
            print(
                "Command output summary: "
                f"{summarize_process_output(result.stdout, result.stderr)}"
            )
            if result.returncode == 2 and any(
                "Unknown voxel size:" in (stream or "")
                for stream in (result.stdout, result.stderr)
            ):
                raise MissingVoxelCalibration
            return False

        print("Conversion successful!")
        return os.path.exists(output_file)

    except MissingVoxelCalibration:
        raise
    except Exception as e:
        print(f"Conversion error: {e}")
        return False


def _export_path(export_root, image, image_id, *, source):
    """Give each attempt its own directory, keeping the original download name.

    Inputs: root, image identity and format. Output: private output path.
    """
    name = _safe_filename(image.getName(), fallback=f"omero_image_{image_id}")
    parent = Path(export_root) / f"image_{int(image_id)}"
    if source:
        parent /= "source"
    parent.mkdir(parents=True, exist_ok=True)
    job = parent / ("export-" + uuid.uuid4().hex)
    job.mkdir(mode=0o700 if source else 0o755)
    return str(job / (name + (".ome.tif" if source else ".ims")))


def _build_export_path(export_root, image, image_id):
    """Inputs: root, image and ID. Output: unique IMS destination."""
    return _export_path(export_root, image, image_id, source=False)


def _build_intermediate_ome_tiff_path(export_root, image, image_id):
    """Inputs: root, image and ID. Output: unique OME-TIFF staging path."""
    return _export_path(export_root, image, image_id, source=True)


def _write_binary_chunk(handle, chunk):
    """Write the binary chunk.

    Inputs: `handle`, `chunk`. Output: `int` count.
    """
    if chunk is None:
        return 0
    if isinstance(chunk, str):
        chunk = chunk.encode("latin-1")
    elif not isinstance(chunk, (bytes, bytearray, memoryview)):
        chunk = bytes(chunk)
    handle.write(chunk)
    return len(chunk)


def _check_cancelled(cancel_requested):
    """Inputs: optional cancellation probe. Output: raises on a confirmed cancellation."""
    if cancel_requested is not None and cancel_requested():
        raise CancelledError("OME-TIFF export cancelled")


def _write_ome_tiff_from_image_wrapper(image, output_handle, cancel_requested=None):
    """Write the OME tiff from image wrapper.

    Inputs: `image`, `output_handle`. Output: `bool`.
    """
    exporter = getattr(image, "exportOmeTiff", None)
    if not callable(exporter):
        return False
    exported = exporter(bufsize=EXPORT_READ_CHUNK_BYTES)
    if isinstance(exported, tuple) and len(exported) == 2:
        expected_size, chunks = exported
        total = 0
        for chunk in chunks:
            _check_cancelled(cancel_requested)
            total += _write_binary_chunk(output_handle, chunk)
        return total > 0 and total == int(expected_size)
    return _write_binary_chunk(output_handle, exported) > 0


def _write_ome_tiff_from_exporter(conn, image_id, output_handle, cancel_requested=None):
    """Write the OME tiff from exporter.

    Inputs: `conn` OMERO gateway connection, `image_id` OMERO image ID, `output_handle`.
    Output: `bool`.
    """
    create_exporter = getattr(conn, "createExporter", None)
    if not callable(create_exporter):
        return False
    exporter = create_exporter()
    try:
        exporter.addImage(int(image_id))
        service_opts = getattr(conn, "SERVICE_OPTS", None)
        try:
            if service_opts is None:
                total_size = exporter.generateTiff()
            else:
                total_size = exporter.generateTiff(service_opts)
        except TypeError:
            total_size = exporter.generateTiff()
        total_size = int(total_size)
        offset = 0
        written = 0
        while offset < total_size:
            _check_cancelled(cancel_requested)
            chunk_size = min(EXPORT_READ_CHUNK_BYTES, total_size - offset)
            chunk = exporter.read(offset, chunk_size)
            if not chunk:
                break
            written += _write_binary_chunk(output_handle, chunk)
            offset += len(chunk)
        return written > 0 and written == total_size
    finally:
        close = getattr(exporter, "close", None)
        if callable(close):
            close()


def _image_requires_pixels_pyramid(image):
    """Return whether OMERO marks the image as requiring a pixels pyramid.

    Inputs: OMERO image wrapper. Output: bool.
    """
    requires_pyramid = getattr(image, "requiresPixelsPyramid", None)
    if not callable(requires_pyramid):
        return False
    try:
        return bool(requires_pyramid())
    except Exception:
        return False


def _positive_int_value(value):
    """Return a positive integer from OMERO rtypes or plain values.

    Inputs: value. Output: positive int or None.
    """
    if hasattr(value, "val"):
        value = value.val
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _positive_int_from_member(owner, method_name, attr_name):
    """Return a positive integer from an object method or attribute.

    Inputs: object plus method and attribute names. Output: positive int or None.
    """
    if owner is None:
        return None
    member = getattr(owner, method_name, None)
    if callable(member):
        try:
            parsed = _positive_int_value(member())
        except Exception:
            parsed = None
        if parsed is not None:
            return parsed
    return _positive_int_value(getattr(owner, attr_name, None))


def _image_axis_size(image, pixels, axis, inferred=None):
    """Return a positive image axis size.

    Inputs: OMERO image, pixels wrapper, axis label, optional inferred size.
    Output: positive int.
    """
    for owner in (image, pixels):
        parsed = _positive_int_from_member(owner, f"getSize{axis}", f"size{axis}")
        if parsed is not None:
            return parsed
    parsed = _positive_int_value(inferred)
    if parsed is not None:
        return parsed
    return 1


def _write_ome_tiff_from_pixels(image, output_handle, cancel_requested=None):
    """Write OME-TIFF directly from OMERO pixel planes.

    Inputs: OMERO image wrapper and output handle. Output: bool.
    """
    get_primary_pixels = getattr(image, "getPrimaryPixels", None)
    if not callable(get_primary_pixels):
        return False
    pixels = get_primary_pixels()
    get_plane = getattr(pixels, "getPlane", None)
    if not callable(get_plane):
        return False

    try:
        import numpy
        import tifffile
    except ImportError as exc:  # pragma: no cover - dependencies are present in CI
        raise RuntimeError(
            "tifffile and numpy are required for OME-TIFF export."
        ) from exc

    first_plane = numpy.asarray(get_plane(0, 0, 0))
    if len(getattr(first_plane, "shape", ())) != 2:
        raise RuntimeError("OMERO pixel plane is not two-dimensional.")
    inferred_y, inferred_x = [int(part) for part in first_plane.shape]
    size_x = _image_axis_size(image, pixels, "X", inferred_x)
    size_y = _image_axis_size(image, pixels, "Y", inferred_y)
    if (size_y, size_x) != (inferred_y, inferred_x):
        raise RuntimeError("OMERO pixel plane dimensions do not match image metadata.")
    size_z = _image_axis_size(image, pixels, "Z")
    size_c = _image_axis_size(image, pixels, "C")
    size_t = _image_axis_size(image, pixels, "T")

    def plane_iterator():
        """Yield planes in the same TZC order declared to tifffile.

        Inputs: none. Output: two-dimensional pixel planes.
        """
        for t_index in range(size_t):
            for z_index in range(size_z):
                for c_index in range(size_c):
                    _check_cancelled(cancel_requested)
                    if t_index == 0 and z_index == 0 and c_index == 0:
                        yield first_plane
                    else:
                        plane = numpy.asarray(get_plane(z_index, c_index, t_index))
                        if (
                            plane.shape != first_plane.shape
                            or plane.dtype != first_plane.dtype
                        ):
                            raise RuntimeError(
                                f"OMERO pixel plane at Z={z_index}, C={c_index}, T={t_index} "
                                "does not match the first plane's shape and data type."
                            )
                        yield plane

    metadata = {"axes": "TZCYX"}
    for axis, value in zip("XYZ", _get_voxel_size_from_image(image)):
        if value is not None:
            metadata[f"PhysicalSize{axis}"] = value
            metadata[f"PhysicalSize{axis}Unit"] = "\u00b5m"
    tifffile.imwrite(
        output_handle,
        data=plane_iterator(),
        shape=(size_t, size_z, size_c, size_y, size_x),
        dtype=first_plane.dtype,
        ome=True,
        metadata=metadata,
        bigtiff=True,
        photometric="minisblack",
        maxworkers=1,
    )
    return output_handle.tell() > 0


def public_ome_tiff_export_failure_message(exc):
    """Return a sanitized OME-TIFF export failure message when recognized.

    Inputs: exception or message. Output: public message or None.
    """
    message = str(exc or "")
    if message.startswith(_OME_TIFF_TOO_LARGE_PUBLIC_PREFIX):
        return message
    match = _OME_TIFF_TOO_LARGE_RE.search(message)
    if not match:
        return None
    return (
        "Selected Image OME-TIFF export is unsupported for large/pyramidal "
        f"Image {match.group('image_id')} "
        f"(sizeX={match.group('size_x')}, sizeY={match.group('size_y')}) "
        "by OMERO's standard OME-TIFF exporter."
    )


def _materialize_ome_tiff_source(
    conn,
    image,
    image_id,
    export_root,
    raise_on_known_failure=False,
    cancel_requested=None,
):
    """A converter-readable OME-TIFF source through OMERO APIs.

    Inputs: `conn` OMERO gateway connection, `image`, `image_id` OMERO image ID,
    `export_root`. Output: `_write_ome_tiff_from_image_wrapper` result.
    """
    output_file = _build_intermediate_ome_tiff_path(export_root, image, image_id)
    output_dir = os.path.dirname(output_file)

    def write_from_wrapper(handle):
        """Write the from wrapper.

        Inputs: `handle`. Output: `_write_ome_tiff_from_image_wrapper` result.
        """
        return _write_ome_tiff_from_image_wrapper(image, handle, cancel_requested)

    def write_from_exporter(handle):
        """Write the from exporter.

        Inputs: `handle`. Output: `_write_ome_tiff_from_exporter` result.
        """
        return _write_ome_tiff_from_exporter(conn, image_id, handle, cancel_requested)

    def write_from_pixels(handle):
        """Write the source from OMERO pixel planes.

        Inputs: `handle`. Output: `_write_ome_tiff_from_pixels` result.
        """
        return _write_ome_tiff_from_pixels(image, handle, cancel_requested)

    public_failures = []
    unknown_failure = False
    writers = (
        (write_from_pixels,)
        if _image_requires_pixels_pyramid(image)
        else (write_from_wrapper, write_from_exporter, write_from_pixels)
    )
    cancelled = False
    for writer in writers:
        tmp_file = None
        try:
            _check_cancelled(cancel_requested)
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=output_dir,
                prefix=".ims-export-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_file = handle.name
                wrote_source = writer(handle)
                if wrote_source:
                    handle.flush()
                    os.fsync(handle.fileno())
            if wrote_source:
                _check_cancelled(cancel_requested)
                os.chmod(tmp_file, _PRIVATE_FILE_MODE)
                os.replace(tmp_file, output_file)
                print(f"Prepared OME-TIFF source via OMERO API: {output_file}")
                return output_file
        except CancelledError:
            cancelled = True
            raise
        except Exception as exc:
            public_message = public_ome_tiff_export_failure_message(exc)
            if public_message and public_message not in public_failures:
                public_failures.append(public_message)
            if not public_message:
                unknown_failure = True
            print(f"WARNING: OMERO OME-TIFF export attempt failed: {exc}")
        finally:
            if tmp_file and os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except OSError as cleanup_exc:
                    logger.debug(
                        "Suppressed non-fatal exception in IMS_Export.py",
                        exc_info=cleanup_exc,
                    )
            if cancelled:
                with suppress(OSError):
                    os.rmdir(output_dir)
    with suppress(OSError):
        os.rmdir(output_dir)
    if raise_on_known_failure and public_failures and not unknown_failure:
        raise RuntimeError(public_failures[-1])
    print("ERROR: OMERO OME-TIFF export did not produce a readable source file")
    return None


def materialize_ome_tiff_source(
    conn, image, image_id, export_root, cancel_requested=None
):
    """Materialize a converter-readable OME-TIFF source through OMERO APIs.

    Inputs: OMERO connection, image, image id, and export root. Output: path or None.
    """
    return _materialize_ome_tiff_source(
        conn,
        image,
        image_id,
        export_root,
        raise_on_known_failure=True,
        cancel_requested=cancel_requested,
    )


def _remove_intermediate_source(path):
    """Remove the intermediate source.

    Inputs: `path` path. Output: None.
    """
    try:
        if path and os.path.exists(path):
            os.remove(path)
        if path and Path(path).parent.name.startswith("export-"):
            with suppress(OSError):
                Path(path).parent.rmdir()
    except OSError as exc:
        print(f"WARNING: Failed to remove temporary source file {path}: {exc}")


def run_conversion(conn, image_id, export_root):
    """Convert an OMERO image to IMS and return the export result.

    Inputs: `conn`, `image_id`, `export_root`. Output: tuple.
    """
    image = conn.getObject("Image", image_id)
    if not image:
        return (False, f"Image {image_id} not found", None)

    print(f"Converting image: {image.getName()} (ID: {image_id})")

    input_file = get_original_file_path(conn, image)
    generated_input = False
    existing_input = _existing_regular_path(input_file) if input_file else None
    if existing_input is not None:
        input_file = str(existing_input)
        print(f"Input file: {input_file}")
    else:
        if input_file:
            print(
                "Original source file is not available in this runtime; "
                "exporting OME-TIFF through OMERO API"
            )
        else:
            print(
                "Original source file path is unavailable; "
                "exporting OME-TIFF through OMERO API"
            )
        input_file = _materialize_ome_tiff_source(conn, image, image_id, export_root)
        generated_input = input_file is not None
        if not input_file:
            return (False, "Could not prepare source image for IMS conversion", None)

    output_file = None
    success = False
    try:
        output_file = _build_export_path(export_root, image, image_id)
        success = convert_to_ims(image, input_file, output_file)
        if not success:
            return (False, "Conversion to IMS failed", None)
    except MissingVoxelCalibration:
        return (False, "IMS requires calibrated X, Y and Z voxel sizes", None)
    finally:
        if output_file and not success:
            _remove_intermediate_source(output_file)
        if generated_input:
            _remove_intermediate_source(input_file)

    return (True, f"Successfully exported IMS: {output_file}", output_file)


def run_script():
    # Resolve export root and ensure directory exists here (inside run_script),
    # NOT at module level, so the OMERO processor can parse parameters without
    # triggering filesystem side-effects that cause ValidationException:
    # 'Can't find params for <id>'.
    """The script entrypoint.

    Inputs: no caller arguments. Output: performs the documented action and returns None.
    """
    client = scripts.client(
        "IMS_Export.py",
        """Export an OMERO image to IMS format using ImarisConvertBioformats.""",
        scripts.Long(
            "Image_ID",
            optional=False,
            grouping="1",
            description="ID of the image to export to IMS format",
        ),
        namespaces=["omero.export"],
        version="1.0.0",
        authors=["Efstratios Mitridis"],
        institutions=["OMERO Imaris Connector"],
        contact="mitridisefstratios@gmail.com",
    )
    try:
        params = client.getInputs(unwrap=True)
        image_id = params.get("Image_ID")
        conn = BlitzGateway(client_obj=client)
        conn.SERVICE_OPTS.setOmeroGroup(-1)  # Enable cross-group access
        export_root = _get_export_root(conn)
        os.makedirs(export_root, exist_ok=True)
        success, message, export_path = run_conversion(conn, image_id, export_root)
        client.setOutput("Message", rstring(message))

        if success and export_path and os.path.exists(export_path):
            # Attach the IMS file as a FileAnnotation to the image
            # This makes it downloadable from the Activities panel
            try:
                image = conn.getObject("Image", image_id)
                if image:
                    # Switch to the image's group for write operations
                    image_group = image.getDetails().getGroup().getId()
                    conn.SERVICE_OPTS.setOmeroGroup(image_group)

                    # Create file annotation
                    file_ann = conn.createFileAnnfromLocalFile(
                        export_path,
                        mimetype="application/octet-stream",
                        ns="omero.export.ims",
                        desc=f"IMS export of {image.getName()}",
                    )

                    # Link to image
                    image.linkAnnotation(file_ann)

                    # Return the file annotation object so OMERO.web shows a download button
                    try:
                        file_ann_obj = getattr(file_ann, "_obj", None)
                        if file_ann_obj is not None:
                            client.setOutput(
                                "File_Annotation", omero.rtypes.robject(file_ann_obj)
                            )
                    except Exception as output_error:
                        print(
                            f"WARNING: Failed to set File_Annotation output: {output_error}"
                        )
                    # Also return the ID for clients that only parse numeric outputs
                    client.setOutput(
                        "File_Annotation_Id", omero.rtypes.rlong(file_ann.getId())
                    )
                    client.setOutput("Export_Path", rstring(export_path))
                    client.setOutput(
                        "Export_Name", rstring(os.path.basename(export_path))
                    )

                    print(
                        f"Attached file annotation {file_ann.getId()} to image {image_id}"
                    )
                else:
                    print(
                        f"WARNING: Could not retrieve image {image_id} to attach file"
                    )
                    client.setOutput("Export_Path", rstring(export_path))
                    client.setOutput(
                        "Export_Name", rstring(os.path.basename(export_path))
                    )
            except Exception as e:
                print(f"WARNING: Failed to attach file annotation: {e}")
                import traceback

                traceback.print_exc()
                # Still return the path even if attachment fails
                client.setOutput("Export_Path", rstring(export_path))
                client.setOutput("Export_Name", rstring(os.path.basename(export_path)))

    except Exception as e:
        client.setOutput("Message", rstring(f"Script error: {e}"))
        import traceback

        traceback.print_exc()
    finally:
        client.closeSession()


if __name__ == "__main__":
    run_script()
