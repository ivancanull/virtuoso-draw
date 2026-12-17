// Virtuoso placement transforms. Must match virtuoso_draw/geometry.py
// (tests/test_geometry_parity.py checks the table), which was verified
// against Virtuoso dbTransformPoint for all eight orientations.
(function () {
  // [a, b, c, d]: x' = a*x + b*y + X, y' = c*x + d*y + Y. Mirror before rotation.
  const ORIENTATIONS = {
    R0: [1, 0, 0, 1],
    R90: [0, -1, 1, 0],
    R180: [-1, 0, 0, -1],
    R270: [0, 1, -1, 0],
    MY: [-1, 0, 0, 1],
    MX: [1, 0, 0, -1],
    MYR90: [0, -1, -1, 0],
    MXR90: [0, 1, 1, 0],
  };

  function matrix(orientation) {
    const m = ORIENTATIONS[orientation];
    if (!m) throw new Error("unsupported orientation: " + orientation);
    return m;
  }

  function transformPoint(point, xy, orientation) {
    const [a, b, c, d] = matrix(orientation);
    return [a * point[0] + b * point[1] + xy[0], c * point[0] + d * point[1] + xy[1]];
  }

  function applyVector(vector, orientation) {
    const [a, b, c, d] = matrix(orientation);
    return [a * vector[0] + b * vector[1], c * vector[0] + d * vector[1]];
  }

  // SVG matrix for drawing symbol-local shapes given in screen-local (x, -y) coordinates.
  function svgMatrix(xy, orientation) {
    const [a, b, c, d] = matrix(orientation);
    return `matrix(${a} ${-c} ${-b} ${d} ${xy[0]} ${-xy[1]})`;
  }

  window.CanvasGeometry = { ORIENTATIONS, transformPoint, applyVector, svgMatrix };
})();
