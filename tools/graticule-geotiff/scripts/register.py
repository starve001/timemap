"""Register a scanned graticule map and write a north-up EPSG:3857 GeoTIFF."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import rasterio

# 兼容 PYTHONSAFEPATH（脚本目录不进 sys.path 的环境），确保可导入同目录的 models
sys.path.insert(0, str(Path(__file__).resolve().parent))
from models import fit_model, mercator_y  # noqa: E402
from PIL import Image, ImageDraw
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from rasterio.windows import Window
from scipy.ndimage import map_coordinates
from scipy.spatial import cKDTree

METRES_PER_DEGREE = np.pi * 6378137 / 180


def read_job(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def select_model(loc, px):
    candidates = []
    for name, minimum in [
        ("geographic", 3),
        ("mercator", 3),
        ("conic", 8),
        ("quadratic", 7),
    ]:
        if len(loc) < minimum:
            continue
        try:
            model = fit_model(name, loc, px)
            errors = []
            if len(loc) > 3:
                for i in range(len(loc)):
                    keep = np.arange(len(loc)) != i
                    trial = fit_model(name, loc[keep], px[keep])
                    errors.append(np.linalg.norm(trial(*loc[i]) - px[i]))
            score = float(np.sqrt(np.mean(np.square(errors)))) if errors else 0.0
            candidates.append((score, name, model))
        except (ValueError, np.linalg.LinAlgError):
            continue
    if not candidates:
        raise ValueError("Training points do not determine a stable mapping")
    # Models within a quarter source pixel are practically indistinguishable.
    best = min(item[0] for item in candidates)
    return next(item for item in candidates if item[0] <= best + 0.25)


def jacobian(model, ll):
    step = 1e-5
    base = model(*ll.T)
    dx = (model(ll[:, 0] + step, ll[:, 1]) - base) / step
    dy = (model(ll[:, 0], ll[:, 1] + step) - base) / step
    return np.stack([dx, dy], axis=-1)


def invert(model, target, seeds, loc):
    ll = loc[seeds].copy()
    for _ in range(25):
        delta = model(*ll.T) - target
        if np.max(np.linalg.norm(delta, axis=1)) < 0.02:
            break
        ll -= np.linalg.solve(jacobian(model, ll), delta[..., None])[..., 0]
        if not np.all(np.isfinite(ll)) or np.any(abs(ll[:, 1]) >= 89.9):
            raise ValueError(
                "Unstable frame extrapolation. Add control near the map edges."
            )
    if np.max(np.linalg.norm(model(*ll.T) - target, axis=1)) > 0.1:
        raise ValueError("Frame inversion failed. Check frame and control points.")
    return ll


def points_mask(size, job):
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    for fill, polygons in [(255, [job["frame"]]), (0, job.get("exclude", []))]:
        for ring in polygons:
            coords = np.array(ring, dtype=float)
            if (
                coords.ndim != 2
                or coords.shape[1] != 2
                or len(coords) < 3
                or not np.isfinite(coords).all()
                or np.any(coords < 0)
                or np.any(coords > np.array(size) - 1)
            ):
                raise ValueError("Invalid frame or exclusion polygon")
            draw.polygon([tuple(p) for p in coords], fill)
    return mask


def register(image_path, job_path, dest):
    job = read_job(job_path)
    if dest.exists():
        raise ValueError(f"Output already exists: {dest}")
    digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
    with Image.open(image_path) as im:
        size = im.size
        if job["sha256"].lower() != digest or list(size) != job["size"]:
            raise ValueError(
                "Image identity or dimensions differ from the measured sheet"
            )
        rgba = np.array(im.convert("RGBA"))
    mask = np.asarray(points_mask(size, job))
    rgba[:, :, 3] = np.minimum(rgba[:, :, 3], mask)
    rows = job["points"]
    pts = np.asarray([p[:4] for p in rows], dtype=float)
    roles = np.array([p[4] for p in rows])
    px, loc = pts[:, :2], pts[:, 2:]
    train, check = roles == "fit", roles == "check"
    if (
        not np.isfinite(pts).all()
        or np.any(px < 0)
        or np.any(px > np.array(size) - 1)
        or np.any(abs(loc[:, 1]) > 85.05112878)
        or np.any(abs(loc[:, 0]) > 180)
        or np.ptp(loc[:, 0]) >= 180
        or len(np.unique(loc, axis=0)) != len(loc)
        or len(np.unique(px, axis=0)) != len(px)
        or not np.all(train | check)
        or train.sum() < 3
        or check.sum() < 1
    ):
        raise ValueError("Check coordinates, unique intersections and fit/check roles")
    if np.any(
        rgba[np.rint(px[:, 1]).astype(int), np.rint(px[:, 0]).astype(int), 3] == 0
    ):
        raise ValueError("Control point outside the visible main map")
    _score, name, model = select_model(loc[train], px[train])
    errors = np.linalg.norm(model(*loc.T) - px, axis=1)
    rms = float(np.sqrt(np.mean(errors[check] ** 2)))
    limit = float(job.get("tolerance_px", 4))
    print(
        f"{name}, held-out RMSE {rms:.2f} source px, maximum {errors[check].max():.2f}",
        flush=True,
    )
    if not np.isfinite(limit) or limit <= 0 or rms > limit or errors.max() > 2 * limit:
        raise ValueError(
            f"Registration exceeds tolerance. Inspect point errors: {errors.round(2)}"
        )

    # Keep the independently evaluated fit for the final product.
    ring = np.asarray(job["frame"], dtype=float)
    edge = np.concatenate(
        [
            np.linspace(a, b, max(16, int(np.linalg.norm(b - a) / 8)))
            for a, b in zip(ring, np.roll(ring, -1, axis=0))
        ]
    )
    # Validate the inverse across the map as well as along its boundary.
    yy, xx = np.mgrid[0 : size[1] : complex(0, 25), 0 : size[0] : complex(0, 25)]
    yy = np.clip(yy.astype(int), 0, size[1] - 1)
    xx = np.clip(xx.astype(int), 0, size[0] - 1)
    inside = mask[yy, xx] > 0
    probes = np.vstack([edge, np.column_stack([xx[inside], yy[inside]])])
    near = cKDTree(px[train]).query(probes)[1]
    domain = invert(model, probes, near, loc[train])
    if (
        np.any(abs(domain[:, 1]) > 85.05112878)
        or np.any(abs(domain[:, 0]) > 180)
        or np.ptp(domain[:, 0]) >= 180
    ):
        raise ValueError(
            "Split the sheet at the dateline or crop to the Web Mercator domain"
        )
    determinants = np.linalg.det(jacobian(model, domain))
    if not np.all(determinants * determinants[0] > 0):
        raise ValueError("Folded transformation. Add controls and inspect the frame.")
    ex, ey = domain[: len(edge)].T
    ex = ex * METRES_PER_DEGREE
    ey = mercator_y(ey) * METRES_PER_DEGREE
    area_scale = METRES_PER_DEGREE**2 / np.cos(np.deg2rad(loc[train, 1]))
    native = np.median(
        np.sqrt(area_scale / abs(np.linalg.det(jacobian(model, loc[train]))))
    )
    res = float(job.get("pixel_m", native))
    if not np.isfinite(res) or res <= 0:
        raise ValueError("pixel_m must be positive")
    left = np.floor(ex.min() / res) * res - res
    top = np.ceil(ey.max() / res) * res + res
    width = int(np.ceil((ex.max() - left) / res)) + 1
    height = int(np.ceil((top - ey.min()) / res)) + 1
    if width * height > job.get("max_output_pixels", 150_000_000):
        raise ValueError(
            f"Proposed raster {width} x {height}. Check bounds and pixel_m."
        )
    transform = from_origin(left, top, res, res)
    profile = {
        "driver": "GTiff",
        "width": width,
        "height": height,
        "count": 4,
        "dtype": "uint8",
        "crs": "EPSG:3857",
        "transform": transform,
        "tiled": True,
        "compress": "deflate",
        "photometric": "RGB",
        "alpha": "YES",
        "predictor": 2,
        "bigtiff": "IF_SAFER",
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "model": name,
        "fit_count": int(train.sum()),
        "check_count": int(check.sum()),
        "check_rms_px": rms,
        "check_max_px": float(errors[check].max()),
        "point_errors_px": errors.round(3).tolist(),
        "pixel_m": res,
        "assumed_graticule_datum": "WGS84",
        "job": job,
    }
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        part = Path(temp) / "raster.tif"
        with rasterio.open(part, "w", **profile) as dst:
            dst.colorinterp = (
                ColorInterp.red,
                ColorInterp.green,
                ColorInterp.blue,
                ColorInterp.alpha,
            )
            for _, win in dst.block_windows(1):
                lon = (
                    left + (win.col_off + np.arange(win.width) + 0.5) * res
                ) / METRES_PER_DEGREE
                north = top - (win.row_off + np.arange(win.height) + 0.5) * res
                lat = np.rad2deg(np.arctan(np.sinh(north / 6378137)))
                xy = model(lon[None, :], lat[:, None])
                view = np.stack([xy[..., 1], xy[..., 0]])
                values = np.stack(
                    [
                        map_coordinates(
                            rgba[:, :, c],
                            view,
                            order=int(c < 3),
                            mode="constant",
                            cval=0,
                        )
                        for c in range(4)
                    ]
                )
                values[:, values[3] == 0] = 0
                dst.write(values, window=win)
            dst.update_tags(REGISTRATION_JSON=json.dumps(report, ensure_ascii=True))
        with rasterio.open(part) as ds:
            if (
                ds.crs.to_epsg() != 3857
                or ds.colorinterp[-1] != ColorInterp.alpha
                or ds.transform != transform
            ):
                raise ValueError("GeoTIFF metadata verification failed")
            for lon, lat in loc[check]:
                row, col = ds.index(
                    lon * METRES_PER_DEGREE, mercator_y(lat) * METRES_PER_DEGREE
                )
                if ds.read(4, window=Window(col, row, 1, 1)).max(initial=0) == 0:
                    raise ValueError("A validation point falls outside output coverage")
        # Atomic no-clobber publication on filesystems supporting hard links.
        try:
            os.link(part, dest)
        except FileExistsError:
            raise
        except OSError:
            import shutil

            with dest.open("xb") as output, part.open("rb") as source:
                try:
                    shutil.copyfileobj(source, output)
                except BaseException:
                    output.close()
                    dest.unlink(missing_ok=True)
                    raise
    print(f"{dest} | {width} x {height} | {res:.2f} m/px")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("job", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    register(args.image, args.job, args.output)
