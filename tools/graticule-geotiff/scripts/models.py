"""Map printed longitude and latitude to original, zero-based pixel centres."""

import numpy as np
from scipy.optimize import least_squares


def mercator_y(lat):
    return np.rad2deg(np.arcsinh(np.tan(np.deg2rad(lat))))


def fit_model(name, locations, pixels):
    centre = locations.mean(axis=0)
    scale = np.ptp(locations, axis=0)
    if np.any(scale == 0):
        raise ValueError("The training points must span both axes.")

    def linear_fit(features):
        matrix = features(*locations.T)
        coeff, _, rank, _ = np.linalg.lstsq(matrix, pixels, rcond=None)
        if rank != matrix.shape[1] or np.linalg.cond(matrix) > 1e8:
            raise ValueError("Degenerate training point layout")
        return lambda lon, lat: features(lon, lat) @ coeff

    if name in ("geographic", "mercator", "quadratic"):

        def features(lon, lat):
            u = (lon - centre[0]) / scale[0]
            v = (lat - centre[1]) / scale[1]
            if name == "mercator":
                v = (mercator_y(lat) - mercator_y(centre[1])) / scale[1]
            u, v = np.broadcast_arrays(u, v)
            terms = [np.ones_like(u), u, v]
            if name == "quadratic":
                terms.extend([u * u, u * v, v * v])
            return np.stack(terms, axis=-1)

        return linear_fit(features)

    # Empirical conic graticule. The affine fit also absorbs scan rotation,
    # skew, and unequal x/y scan scales. Degrees of freedom depend on parallels.
    degree = min(3, len(np.unique(locations[:, 1])) - 1)

    def features(lon, lat, params):
        theta = np.deg2rad(lon - centre[0]) * params[0]
        v = (lat - centre[1]) / scale[1]
        radius = np.polynomial.polynomial.polyval(v, [1.0, *params[1:]])
        a, b = np.broadcast_arrays(radius * np.sin(theta), radius * np.cos(theta) - 1)
        return np.stack([np.ones_like(a), a, b], axis=-1)

    def residual(params):
        matrix = features(*locations.T, params)
        coeff = np.linalg.lstsq(matrix, pixels, rcond=None)[0]
        return (matrix @ coeff - pixels).ravel()

    initial = [0.6, -0.4 if centre[1] >= 0 else 0.4] + [0.0] * (degree - 1)
    fitted = least_squares(
        residual, initial, bounds=([0.02] + [-4] * degree, [1.1] + [4] * degree)
    )
    if not fitted.success:
        raise ValueError("Cone fit did not converge")
    return linear_fit(lambda lon, lat: features(lon, lat, fitted.x))
