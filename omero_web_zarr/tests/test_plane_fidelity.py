"""Verify the display pipeline against raw samples and real Dask task execution."""

from types import SimpleNamespace

import dask
import dask.array as da
import numpy as np
import pytest

from omero_web_zarr.utils import read_store_backed_plane, render_store_backed_plane
import zarr
from zarr.storage import MemoryStore, WrapperStore


def test_single_channel_window_independent_of_explicit_channel_axis():
    """Inputs: equal YX and CYX data. Output: matching per-tile contrast and explicit channel color."""
    pixels = np.array([[10, 20, 30, 40]], dtype=np.uint16)
    for axes, array in (("yx", pixels), ("cyx", pixels[None])):
        node = SimpleNamespace(
            data=[array],
            metadata={
                "axes": list(axes),
                "contrast_limits": [[0, 100]],
                "colormap": ["00FF00"],
            },
        )
        expected = np.zeros((1, 4, 3), dtype=np.uint8)
        expected[0, :, 1] = [26, 51, 76, 102]
        np.testing.assert_array_equal(render_store_backed_plane(node), expected)
        for x in range(4):
            tile = render_store_backed_plane(node, x=x, y=0, width=1, height=1)
            np.testing.assert_array_equal(tile, expected[:, x : x + 1])


@pytest.mark.parametrize(
    "values",
    [
        np.array([2**31, 2**31 + 1, 2**31 + 2], dtype=np.uint32),
        np.array([2**63, 2**63 + 1, 2**63 + 2], dtype=np.uint64),
        np.array([-(2**62), -(2**62) + 1, -(2**62) + 2], dtype=np.int64),
        np.array([10.0, 10.0 + 2**-38, 10.0 + 2**-37], dtype=np.float64),
        np.array([-3e38, 0, 3e38], dtype=np.float32),
        np.array([-1e308, 0, 1e308], dtype=np.float64),
    ],
)
@pytest.mark.parametrize("window", [True, False])
def test_high_dynamic_range_display(values, window):
    """Inputs: adjacent high-count samples or finite extremes. Output: distinct, monotonic values."""
    source = values[None]
    original = source.copy()
    metadata = {"axes": ["y", "x"]}
    if window:
        metadata["contrast_limits"] = [[values[0].item(), values[-1].item()]]
    node = SimpleNamespace(data=[source], metadata=metadata)
    with np.errstate(all="raise"):
        np.testing.assert_array_equal(render_store_backed_plane(node), [[0, 128, 255]])
    np.testing.assert_array_equal(source, original)


def test_declared_spatial_order_and_region_follow_yx_convention():
    """Inputs: non-square XY layout with trailing channel. Output: region indexed in Y,X order."""
    array = np.arange(60, dtype=np.uint16).reshape(5, 6, 2)
    node = SimpleNamespace(data=[array], metadata={"axes": ["x", "y", "c"]})
    samples, axes = read_store_backed_plane(node, x=1, y=2, width=3, height=2)
    assert axes == ["c", "y", "x"]
    np.testing.assert_array_equal(samples, np.transpose(array[1:4, 2:4], (2, 1, 0)))


@pytest.mark.parametrize("visible", [[False, True, False, True], [False] * 4])
def test_hidden_dask_channels_are_not_loaded(visible):
    """Inputs: independently chunked channel jobs. Output: only visible tasks run, retaining their colors."""
    reads = []

    @dask.delayed
    def load(index):
        """Inputs: original channel ID. Output: known plane and observable read count."""
        reads.append(index)
        return np.full((2, 3), index + 1, dtype=np.uint16)

    layers = [da.from_delayed(load(i), shape=(2, 3), dtype=np.uint16) for i in range(4)]
    node = SimpleNamespace(
        data=[da.stack(layers, axis=2)],
        metadata={
            "axes": ["y", "x", "c"],
            "visible": visible,
            "contrast_limits": [[0, 4]] * 4,
            "colormap": ["FFFFFF", "FF0000", "00FF00", "0000FF"],
        },
    )
    with dask.config.set(scheduler="synchronous"):
        rendered = render_store_backed_plane(node)
        assert sorted(reads) == [i for i in range(4) if visible[i]]
        if any(visible):
            assert rendered.shape == (2, 3, 3)
            assert tuple(rendered[0, 0]) == (128, 0, 255)
        else:
            assert rendered.shape == (2, 3) and not rendered.any()
        reads.clear()
        source, axes = read_store_backed_plane(node)
        assert sorted(reads) == [0, 1, 2, 3]
        assert axes == ["c", "y", "x"]
        assert source[:, 0, 0].tolist() == [1, 2, 3, 4]


def test_empty_spatial_dimension_stays_empty():
    """Inputs: a dataset that has not received rows yet. Output: no invented samples."""
    node = SimpleNamespace(
        data=[np.empty((0, 4), dtype=np.uint16)], metadata={"axes": ["y", "x"]}
    )
    out = render_store_backed_plane(node)
    assert out.shape == (0, 4) and out.dtype == np.uint8


@pytest.mark.parametrize("version", [2, 3])
def test_native_chunk_selection_obeys_region_and_channel_masks(version):
    """Inputs: two native store formats. Output: two reads for two visible channels, none if hidden."""
    reads = []

    class CountingStore(WrapperStore):
        """Trace real reads without replacing the codec or indexing implementation."""

        async def get(self, key, prototype, byte_range=None):
            """Inputs: storage key, destination and range. Output: requested block."""
            reads.append(key)
            return await super().get(key, prototype, byte_range)

    store = CountingStore(MemoryStore())
    shape = (2, 4, 2, 6, 8)
    array = zarr.create_array(
        store=store,
        shape=shape,
        chunks=(1, 1, 1, 3, 4),
        dtype="uint16",
        zarr_format=version,
    )
    source = np.arange(np.prod(shape), dtype=np.uint16).reshape(shape)
    array[:] = source
    metadata = {
        "axes": list("tczyx"),
        "visible": [False, True, False, True],
        "colormap": ["000000", "FF0000", "00FF00", "0000FF"],
        "contrast_limits": [[0, 1000]] * 4,
    }
    node = SimpleNamespace(data=[array], metadata=metadata)
    reads.clear()
    kwargs = {"z": 1, "t": 1, "x": 4, "y": 3, "width": 4, "height": 3}
    tile = render_store_backed_plane(node, **kwargs)
    assert len(reads) == 2, reads
    np.testing.assert_array_equal(
        tile[:, :, 0], np.rint(source[1, 1, 1, 3:, 4:] * 0.255)
    )
    np.testing.assert_array_equal(
        tile[:, :, 2], np.rint(source[1, 3, 1, 3:, 4:] * 0.255)
    )
    assert not tile[:, :, 1].any()
    reads.clear()
    metadata["visible"] = [False] * 4
    black = render_store_backed_plane(node, **kwargs)
    assert black.shape == (3, 4) and not black.any() and not reads
