/* === Screensaver Mode: GL Dither (WebGL2 GPU Bayer Dither - Multi-Pattern) === */

    // GPU Bayer 8x8 ordered dithering with selectable gradient pattern.
    // Pattern is chosen via ditherPattern preference (engine head state).

    (function () {

      // --- Shared GLSL fragments ---
      var BAYER_GLSL = [
        'float bayer8(vec2 pos) {',
        '    ivec2 p = ivec2(mod(pos, 8.0));',
        '    float m[64] = float[64](',
        '         0.0, 32.0,  8.0, 40.0,  2.0, 34.0, 10.0, 42.0,',
        '        48.0, 16.0, 56.0, 24.0, 50.0, 18.0, 58.0, 26.0,',
        '        12.0, 44.0,  4.0, 36.0, 14.0, 46.0,  6.0, 38.0,',
        '        60.0, 28.0, 52.0, 20.0, 62.0, 30.0, 54.0, 22.0,',
        '         3.0, 35.0, 11.0, 43.0,  1.0, 33.0,  9.0, 41.0,',
        '        51.0, 19.0, 59.0, 27.0, 49.0, 17.0, 57.0, 25.0,',
        '        15.0, 47.0,  7.0, 39.0, 13.0, 45.0,  5.0, 37.0,',
        '        63.0, 31.0, 55.0, 23.0, 61.0, 29.0, 53.0, 21.0',
        '    );',
        '    return m[p.x + p.y * 8] / 64.0;',
        '}'
      ].join('\n');

      // Animated Voronoi edge distance (F2 - F1); only compiled for patterns
      // that list it in NEEDS_VORONOI.
      var VORONOI_GLSL = [
        'vec2 vorHash(vec2 p) {',
        '    p = vec2(dot(p, vec2(127.1, 311.7)), dot(p, vec2(269.5, 183.3)));',
        '    return fract(sin(p) * 43758.5453);',
        '}',
        '// xyzw = seam distance (F2 - F1), F1, hash of the winning cell.',
        'vec4 vorCell(vec2 x, float tm, float k) {',
        '    vec2 n = floor(x);',
        '    vec2 f = fract(x);',
        '    float d1 = 8.0;',
        '    float d2 = 8.0;',
        '    vec2 id = vec2(0.0);',
        '    for (int j = -1; j <= 1; j++) {',
        '        for (int i = -1; i <= 1; i++) {',
        '            vec2 g = vec2(float(i), float(j));',
        '            vec2 o = 0.5 + 0.5 * sin(tm + 6.2831853 * vorHash(n + g));',
        '            vec2 v = max(abs(g + o - f), 1e-5);',
        '            float d = pow(pow(v.x, k) + pow(v.y, k), 1.0 / k);',
        '            if (d < d1) { d2 = d1; d1 = d; id = vorHash(n + g); }',
        '            else if (d < d2) { d2 = d; }',
        '        }',
        '    }',
        '    return vec4(d2 - d1, d1, id);',
        '}',
        'float vorEdge(vec2 x, float tm, float k) {',
        '    return vorCell(x, tm, k).x;',
        '}'
      ].join('\n');
      var NEEDS_VORONOI = {
        seamfold: true, fracture: true, inkseam: true,
        worley: true, worleyseams: true, worleytiles: true, lavalamp: true
      };

      // 3D gradient noise plus a Musgrave ridged multifractal; only compiled
      // for patterns that list it in NEEDS_NOISE.
      var NOISE_GLSL = [
        'vec3 gHash(vec3 p) {',
        '    p = vec3(dot(p, vec3(127.1, 311.7, 74.7)),',
        '             dot(p, vec3(269.5, 183.3, 246.1)),',
        '             dot(p, vec3(113.5, 271.9, 124.6)));',
        '    return fract(sin(p) * 43758.5453) * 2.0 - 1.0;',
        '}',
        'float gNoise(vec3 x) {',
        '    vec3 i = floor(x);',
        '    vec3 f = fract(x);',
        '    vec3 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);',
        '    float n000 = dot(gHash(i),                  f);',
        '    float n100 = dot(gHash(i + vec3(1,0,0)),    f - vec3(1,0,0));',
        '    float n010 = dot(gHash(i + vec3(0,1,0)),    f - vec3(0,1,0));',
        '    float n110 = dot(gHash(i + vec3(1,1,0)),    f - vec3(1,1,0));',
        '    float n001 = dot(gHash(i + vec3(0,0,1)),    f - vec3(0,0,1));',
        '    float n101 = dot(gHash(i + vec3(1,0,1)),    f - vec3(1,0,1));',
        '    float n011 = dot(gHash(i + vec3(0,1,1)),    f - vec3(0,1,1));',
        '    float n111 = dot(gHash(i + vec3(1,1,1)),    f - vec3(1,1,1));',
        '    return mix(mix(mix(n000, n100, u.x), mix(n010, n110, u.x), u.y),',
        '               mix(mix(n001, n101, u.x), mix(n011, n111, u.x), u.y), u.z);',
        '}',
        'float ridgedMF(vec3 p) {',
        '    float sum = 0.0;',
        '    float norm = 0.0;',
        '    float amp = 1.0;',
        '    float weight = 1.0;',
        '    for (int i = 0; i < 4; i++) {',
        '        float n = 1.0 - abs(gNoise(p) * 1.4);',
        '        n = n * n * weight;',
        '        weight = clamp(n * 2.0, 0.0, 1.0);',
        '        sum += n * amp;',
        '        norm += amp;',
        '        amp *= 0.5;',
        '        p = p * 2.03 + vec3(17.1, 9.2, 3.7);',
        '    }',
        '    return sum / norm;',
        '}'
      ].join('\n');
      var NEEDS_NOISE = { iris: true, fracture: true, ridged: true, ridgedpulse: true, billow: true };

      // --- Pattern-specific main() bodies ---
      // Each computes a float `val` from the continuous fields available in
      // main(): cellPos (0..1 cell center), cellUv (pixel coords), t (time).
      // Hash-lattice noise is gated in per pattern via the NEEDS_* tables.

      var PATTERN_MAIN = {};
      // Optional per-pattern GLSL helper functions, emitted before main().
      var PATTERN_HELPERS = {};

      PATTERN_MAIN.trig = [
        '    float cx = 0.5 + sin(t * 0.4) * 0.3;',
        '    float cy = 0.5 + cos(t * 0.3) * 0.3;',
        '    vec2 d = cellPos - vec2(cx, cy);',
        '    float dist = length(d);',
        '    float g1 = 0.5 + 0.5 * sin(dist * 6.0 - t * 0.8);',
        '    float g2 = 0.5 + 0.5 * sin((cellUv.x + cellUv.y) * 0.0032 + t * 0.5);',
        '    float g3 = 0.5 + 0.5 * cos((cellUv.y - cellUv.x) * 0.0041 - t * 0.3);',
        '    float val = g1 * 0.5 + g2 * 0.25 + g3 * 0.25;'
      ].join('\n');

      PATTERN_MAIN.interference = [
        '    // Three radial wave emitters drifting on slow orbits; their',
        '    // overlapping ripples interfere into a living moire.',
        '    // Cropped 3.3x into the field so the ripples read large.',
        '    vec2 zp = (cellPos - 0.5) / 3.3 + 0.5;',
        '    vec2 s1 = vec2(0.3 + sin(t*0.23)*0.2, 0.5 + cos(t*0.19)*0.25);',
        '    vec2 s2 = vec2(0.7 + cos(t*0.17)*0.2, 0.4 + sin(t*0.27)*0.25);',
        '    vec2 s3 = vec2(0.5 + sin(t*0.13)*0.3, 0.6 + cos(t*0.21)*0.2);',
        '    float w1 = sin(length(zp - s1) * 34.0 - t * 1.1);',
        '    float w2 = sin(length(zp - s2) * 28.0 - t * 0.9);',
        '    float w3 = sin(length(zp - s3) * 40.0 - t * 1.3);',
        '    float val = 0.5 + 0.16 * (w1 + w2 + w3);'
      ].join('\n');

      PATTERN_MAIN.plasma = [
        '    // Classic demoscene plasma - summed sinusoids in x, y, and radial',
        '    // space around a drifting center.',
        '    float v = 0.0;',
        '    v += sin(cellPos.x * 10.0 + t);',
        '    v += sin((cellPos.y * 10.0 + t) * 0.8);',
        '    v += sin((cellPos.x + cellPos.y) * 10.0 + t * 0.6);',
        '    float cx = cellPos.x + 0.5 * sin(t * 0.33);',
        '    float cy = cellPos.y + 0.5 * cos(t * 0.41);',
        '    v += sin(sqrt(cx*cx + cy*cy) * 14.0 + t);',
        '    float val = 0.5 + 0.125 * v;'
      ].join('\n');

      PATTERN_MAIN.swirl = [
        '    // Polar warp around a drifting center - angle feeds a spiral,',
        '    // radius feeds concentric rings. Reads as a slow vortex.',
        '    // Cropped 3.3x into the field for a tighter vortex.',
        '    vec2 zp = (cellPos - 0.5) / 3.3 + 0.5;',
        '    vec2 c = vec2(0.5 + sin(t*0.15)*0.2, 0.5 + cos(t*0.12)*0.2);',
        '    vec2 d = zp - c;',
        '    float r = length(d);',
        '    float a = atan(d.y, d.x);',
        '    float spiral = sin(a * 3.0 + r * 18.0 - t * 1.2);',
        '    float rings  = sin(r * 22.0 - t * 0.7);',
        '    float val = 0.5 + 0.25 * (spiral * 0.6 + rings * 0.4);'
      ].join('\n');

      PATTERN_MAIN.lissajous = [
        '    // Two orthogonal standing-wave families with incommensurate',
        '    // frequencies - weaves a drifting plaid that never closes a period.',
        '    // Cropped 3.3x into the field so the weave reads large.',
        '    vec2 zp = (cellPos - 0.5) / 3.3 + 0.5;',
        '    float a = sin(zp.x * 18.0 + sin(t*0.3)*2.0);',
        '    float b = sin(zp.y * 23.0 + cos(t*0.27)*2.0);',
        '    float cz = sin((zp.x*13.0 + zp.y*11.0) + t*0.5);',
        '    float val = 0.5 + 0.166 * (a + b + cz);'
      ].join('\n');

      PATTERN_MAIN.tunnel = [
        '    // Polar 1/r depth scroll - reads as infinite flight down a',
        '    // textured tube. Angular spokes add rotational structure.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    float rib = 0.5 + 0.5 * sin(depth * 6.2831);',
        '    float spokes = 0.5 + 0.5 * sin(a * 8.0 + t * 0.5);',
        '    float val = rib * 0.65 + spokes * 0.35;'
      ].join('\n');

      PATTERN_MAIN.kaleidoscope = [
        '    // Center-anchored kaleidoscope: angle folded into mirrored wedges,',
        '    // over a 1/r depth scroll. The wall is textured by an interference',
        '    // stack - several wavefronts at incommensurate frequencies with',
        '    // independently drifting phases, in (angle, depth) space. Their',
        '    // crests form a lattice-free moire that streams toward the viewer',
        '    // and never repeats. Thresholded thin to stay sparse.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    // Mirror-fold the angle into N wedges (kaleidoscope symmetry).',
        '    float wedges = 6.0;',
        '    float seg = 6.2831853 / wedges;',
        '    a = abs(mod(a, seg) - seg * 0.5);',
        '    // Depth scroll - texture streams down the tube toward the viewer.',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    // Interference stack over (foldedAngle, depth). Incommensurate',
        '    // frequencies + independently drifting phases = non-repeating moire.',
        '    float aw = a * 7.0;',
        '    float f1 = sin(depth * 5.0  + aw * 1.0 + t * 0.7);',
        '    float f2 = sin(depth * 8.3  - aw * 1.7 + t * 0.5);',
        '    float f3 = sin(depth * 3.1  + aw * 2.3 - t * 0.4);',
        '    float f4 = sin(depth * 11.7 - aw * 0.6 + t * 0.9);',
        '    // Sum folds the crests into a moire; gentle power lifts midtones',
        '    // while staying in 0..1 so the dither keeps its stippled gradient',
        '    // (no full-fill clipping).',
        '    float sum = (f1 + f2 + f3 + f4) * 0.25;',
        '    float wall = pow(0.5 + 0.5 * sum, 1.3);',
        '    // Depth falloff (#4): fade toward the central vanishing point.',
        '    float falloff = smoothstep(0.0, 0.12, r);',
        '    float val = wall * falloff;'
      ].join('\n');

      // Radial inkblot with N-fold mirror symmetry; the folded angle is
      // rescaled to the six-fold wedge width so each wedge keeps the same texture.
      function inkfoldMain(wedges) {
        return [
        '    // Radial inkblot. Interference stack gives the organic,',
        '    // non-repeating base (lattice-free); borrowed from the Rorschach',
        '    // mode: angular lobe harmonics for complex lobe shapes, and a hard',
        '    // threshold that turns the smooth field into solid ink masses with',
        '    // sparse negative space - the inkblot read, not a smooth gradient.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    // Mirror-fold the angle into N wedges, rotated so one wedge is',
        '    // centered straight up and a mirror axis is vertical.',
        '    float wedges = ' + wedges.toFixed(1) + ';',
        '    float seg = 6.2831853 / wedges;',
        '    a -= 1.5707963 - seg * 0.5;',
        '    a = abs(mod(a, seg) - seg * 0.5) * (wedges / 6.0);',
        '    // Depth scroll - texture streams down the tube toward the viewer.',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    // Interference stack over (foldedAngle, depth) - the organic base.',
        '    float aw = a * 7.0;',
        '    float f1 = sin(depth * 5.0  + aw * 1.0 + t * 0.7);',
        '    float f2 = sin(depth * 8.3  - aw * 1.7 + t * 0.5);',
        '    float f3 = sin(depth * 3.1  + aw * 2.3 - t * 0.4);',
        '    float f4 = sin(depth * 11.7 - aw * 0.6 + t * 0.9);',
        '    float field = (f1 + f2 + f3 + f4) * 0.25;',
        '    // Angular lobe harmonics (Rorschach): multiple harmonics of the',
        '    // folded angle add complex, breathing lobe shapes to the blot edge.',
        '    float lobes = 0.22 * sin(a * 2.0 + t * 0.3)',
        '                + 0.18 * sin(a * 5.0 - t * 0.2)',
        '                + 0.12 * sin(a * 9.0 + t * 0.4);',
        '    float v = 0.5 + 0.5 * field + lobes;',
        '    // Inverted Rorschach: the blot shape is punched OUT as negative',
        '    // space (voids), and the surrounding field is the dithered texture.',
        '    // (1.0 - mask) flips ink and ground. Interior kept mid-range so the',
        '    // downstream val*val squaring does not blow it out to solid.',
        '    float mask = smoothstep(0.46, 0.58, v);',
        '    float wall = (1.0 - mask) * (0.15 + 0.4 * clamp(v, 0.0, 1.0));',
        '    // Depth falloff (#4): fade toward the central vanishing point.',
        '    float falloff = smoothstep(0.0, 0.12, r);',
        '    float val = wall * falloff;'
        ].join('\n');
      }

      PATTERN_MAIN.inkfold = inkfoldMain(6);
      PATTERN_MAIN.inkfold3 = inkfoldMain(3);

      PATTERN_MAIN.seamfold = [
        '    // Kaleidoscope tunnel walls textured with a shifting Voronoi; only',
        '    // the cell seams are lit, the cell interiors stay dark.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    float wedges = 6.0;',
        '    float seg = 6.2831853 / wedges;',
        '    a = abs(mod(a, seg) - seg * 0.5);',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    vec2 q = vec2(a * 4.6, depth * 1.7);',
        '    // Minkowski exponent: 1 = diamond cells, 2 = round, high = squarish.',
        '    // Drifts slowly so the cell shape breathes between the three.',
        '    float k = 2.5 + 1.5 * sin(t * 0.35);',
        '    float e = vorEdge(q, t * 1.6, k);',
        '    // Bright core plus a wide soft halo so the seams bloom into the dark.',
        '    float core = 1.0 - smoothstep(0.0, 0.14, e);',
        '    // Halo is offset so it hits exactly 0 away from the seams; any',
        '    // positive value would light the Bayer threshold-0 cell everywhere.',
        '    float halo = max(exp(-e * 48.0) - 0.02, 0.0);',
        '    float wall = 0.72 * clamp(core + 0.5 * halo, 0.0, 1.0);',
        '    float falloff = smoothstep(0.0, 0.12, r);',
        '    float val = wall * falloff;'
      ].join('\n');

      PATTERN_MAIN.iris = [
        '    // Kaleidoscope tunnel walls veined by a ridged multifractal; only',
        '    // the ridge crests are lit, everything below the cutoff is black.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    float wedges = 6.0;',
        '    float seg = 6.2831853 / wedges;',
        '    a = abs(mod(a, seg) - seg * 0.5);',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    float ridge = ridgedMF(vec3(a * 4.0, depth * 1.4, t * 0.5));',
        '    // Remap above a hard cutoff so the dark ground is exactly 0.',
        '    float vein = clamp((ridge - 0.42) / 0.58, 0.0, 1.0);',
        '    float wall = 0.8 * pow(vein, 1.4);',
        '    float falloff = smoothstep(0.0, 0.12, r);',
        '    float val = wall * falloff;'
      ].join('\n');

      PATTERN_MAIN.fracture = [
        '    // Ridged-noise veins broken up by a shifting Voronoi: each cell',
        '    // samples a different patch of the noise, so veins snap at cell',
        '    // seams like cracked ice, with the seams themselves faintly lit.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    float wedges = 6.0;',
        '    float seg = 6.2831853 / wedges;',
        '    a = abs(mod(a, seg) - seg * 0.5);',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    float k = 2.5 + 1.5 * sin(t * 0.35);',
        '    vec4 vc = vorCell(vec2(a * 3.2, depth * 1.1), t * 1.2, k);',
        '    // Per-cell offset breaks the veins at seams; F1 bends them inside.',
        '    vec2 q = vec2(a * 4.0, depth * 1.4) + vc.zw * 7.0 + vc.y * 0.8;',
        '    float ridge = ridgedMF(vec3(q, t * 0.5));',
        '    float vein = clamp((ridge - 0.42) / 0.58, 0.0, 1.0);',
        '    float seam = 1.0 - smoothstep(0.0, 0.08, vc.x);',
        '    // Both terms hit exactly 0 away from veins and seams (Bayer',
        '    // threshold-0 cell would otherwise speckle the dark ground).',
        '    float wall = 0.8 * pow(vein, 1.4) + 0.35 * seam;',
        '    float falloff = smoothstep(0.0, 0.12, r);',
        '    float val = wall * falloff;'
      ].join('\n');

      PATTERN_MAIN.phasefold = [
        '    // Kaleidoscope with phase-modulated interference: slow modulator',
        '    // waves are fed into each wavefront\'s phase instead of summed, so',
        '    // crests bend and flow like liquid rather than crossing as moire.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    float wedges = 6.0;',
        '    float seg = 6.2831853 / wedges;',
        '    a = abs(mod(a, seg) - seg * 0.5);',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    float aw = a * 7.0;',
        '    // Slow modulators that bend the carrier waves.',
        '    float m1 = sin(aw * 2.0 + t * 0.4);',
        '    float m2 = sin(depth * 2.3 - t * 0.3);',
        '    float m3 = sin(depth * 1.7 + aw * 0.9 + t * 0.2);',
        '    float f1 = sin(depth * 5.0  + aw * 1.0 + 1.6 * m1 + t * 0.7);',
        '    float f2 = sin(depth * 8.3  - aw * 1.7 + 1.2 * m2 + t * 0.5);',
        '    float f3 = sin(depth * 3.1  + aw * 2.3 + 1.4 * m3 - t * 0.4);',
        '    float f4 = sin(depth * 11.7 - aw * 0.6 + 0.9 * m1 + t * 0.9);',
        '    float sum = (f1 + f2 + f3 + f4) * 0.25;',
        '    float wall = pow(0.5 + 0.5 * sum, 1.3);',
        '    float falloff = smoothstep(0.0, 0.12, r);',
        '    float val = wall * falloff;'
      ].join('\n');

      PATTERN_MAIN.logzoom = [
        '    // Kaleidoscope with log-polar depth: depth = -log(r) instead of',
        '    // 1/r, so the zoom runs at a constant rate and repeats in scale -',
        '    // an endless inward zoom rather than a tube that rushes at the edges.',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    float wedges = 6.0;',
        '    float seg = 6.2831853 / wedges;',
        '    a = abs(mod(a, seg) - seg * 0.5);',
        '    // 0.6 scale keeps the depth span close to the 1/r tunnel on screen;',
        '    // max() guards log(0) at the exact center.',
        '    float depth = -0.6 * log(max(r, 1e-4)) + t * 0.6;',
        '    float aw = a * 7.0;',
        '    float f1 = sin(depth * 5.0  + aw * 1.0 + t * 0.7);',
        '    float f2 = sin(depth * 8.3  - aw * 1.7 + t * 0.5);',
        '    float f3 = sin(depth * 3.1  + aw * 2.3 - t * 0.4);',
        '    float f4 = sin(depth * 11.7 - aw * 0.6 + t * 0.9);',
        '    float sum = (f1 + f2 + f3 + f4) * 0.25;',
        '    float wall = pow(0.5 + 0.5 * sum, 1.3);',
        '    float falloff = smoothstep(0.0, 0.12, r);',
        '    float val = wall * falloff;'
      ].join('\n');

      // Shared polar setup for the fold family: N-fold mirrored angle `a`
      // (rescaled to six-fold texture width), 1/r tunnel `depth`, `falloff`.
      function foldPrelude(wedges) {
        return [
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);',
        '    float wedges = ' + wedges.toFixed(1) + ';',
        '    float seg = 6.2831853 / wedges;',
        '    a -= 1.5707963 - seg * 0.5;',
        '    a = abs(mod(a, seg) - seg * 0.5) * (wedges / 6.0);',
        '    float depth = 0.30 / (r + 0.08) + t * 0.6;',
        '    float aw = a * 7.0;',
        '    float falloff = smoothstep(0.0, 0.12, r);'
        ];
      }

      // Ink Fold's organic field `v` (interference stack plus lobe
      // harmonics) over a caller-supplied depth term, and a slow
      // incommensurate `breath` that drifts the ink threshold.
      function inkField(depthExpr) {
        return [
        '    float dz = ' + depthExpr + ';',
        '    float f1 = sin(dz * 5.0  + aw * 1.0 + t * 0.7);',
        '    float f2 = sin(dz * 8.3  - aw * 1.7 + t * 0.5);',
        '    float f3 = sin(dz * 3.1  + aw * 2.3 - t * 0.4);',
        '    float f4 = sin(dz * 11.7 - aw * 0.6 + t * 0.9);',
        '    float field = (f1 + f2 + f3 + f4) * 0.25;',
        '    float lobes = 0.22 * sin(a * 2.0 + t * 0.3)',
        '                + 0.18 * sin(a * 5.0 - t * 0.2)',
        '                + 0.12 * sin(a * 9.0 + t * 0.4);',
        '    float v = 0.5 + 0.5 * field + lobes;',
        '    float breath = 0.07 * sin(t * 0.11) + 0.05 * sin(t * 0.067 + 1.3);'
        ];
      }

      PATTERN_MAIN.inkseam = foldPrelude(6).concat(inkField('depth'), [
        '    // Voronoi seams that only exist outside the ink voids, plus a thin',
        '    // rim tracing each void edge.',
        '    float mask = smoothstep(0.46 + breath, 0.58 + breath, v);',
        '    float k = 2.5 + 1.5 * sin(t * 0.35);',
        '    float e = vorEdge(vec2(a * 4.6, depth * 1.7), t * 1.6, k);',
        '    float core = 1.0 - smoothstep(0.0, 0.12, e);',
        '    float rim = mask * (1.0 - mask) * 4.0;',
        '    float wall = 0.75 * core * (1.0 - mask) + 0.55 * rim;',
        '    float val = wall * falloff;'
      ]).join('\n');

      // Unfolded polar setup for the non-tunnel radial patterns.
      var POLAR_PRELUDE = [
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float a = atan(p.y, p.x);'
      ];

      // Gielis superformula radius at angle aa; m sets the symmetry order.
      PATTERN_HELPERS.superform = [
        'float superR(float aa, float m, float n1, float n2, float n3) {',
        '    float c = pow(abs(cos(m * aa * 0.25)), n2);',
        '    float s = pow(abs(sin(m * aa * 0.25)), n3);',
        '    return min(pow(c + s + 1e-4, -1.0 / n1), 4.0);',
        '}'
      ].join('\n');

      PATTERN_MAIN.superform = POLAR_PRELUDE.concat([
        '    // Nested superformula shells born at the center and drifting out.',
        '    // Each shell rolls fresh symmetry and shape exponents at birth,',
        '    // so stars, petals, polygons and squircles keep recombining.',
        '    float acc = 0.0;',
        '    for (int i = 0; i < 7; i++) {',
        '        float fi = float(i);',
        '        float age = t * 0.11 + fi / 7.0;',
        '        float life = fract(age);',
        '        float gen = floor(age) * 7.0 + fi;',
        '        float h1 = fract(sin(gen * 12.9898) * 43758.5453);',
        '        float h2 = fract(sin(gen * 78.233) * 43758.5453);',
        '        float h3 = fract(sin(gen * 39.425) * 43758.5453);',
        '        float m = 6.0 * (1.0 + floor(h1 * 3.0));',
        '        float n1 = 0.5 + 1.8 * h2 + 0.3 * sin(t * 0.55 + fi);',
        '        float n2 = 0.4 + 2.6 * h3 + 0.4 * sin(t * 0.47 + fi * 2.0);',
        '        float n3 = 0.4 + 2.6 * fract(h2 + h3) + 0.4 * sin(t * 0.37 + fi * 3.0);',
        '        float aa = a + 1.5707963 + 0.35 * sin(t * 0.16 + h1 * 6.28);',
        '        float scale = 0.035 * exp(life * 3.7);',
        '        float R0 = superR(aa, m, n1, n2, n3);',
        '        float R1 = superR(aa + 0.002, m, n1, n2, n3);',
        '        // Radial distance corrected by the curve slope so spikes keep width.',
        '        float slope = (R1 - R0) / 0.002 * scale / max(r, 1e-3);',
        '        float d = abs(r - R0 * scale) / sqrt(1.0 + slope * slope);',
        '        float w = 0.0016 + 0.0014 * life;',
        '        float line = 1.0 - smoothstep(w * 0.5, w, d);',
        '        acc = max(acc, line * sin(life * 3.1415927));',
        '    }',
        '    float val = 0.78 * acc;'
      ]).join('\n');

      // Bessel J_m by midpoint quadrature of its integral form.
      PATTERN_HELPERS.chladni = [
        'float besselJ(float m, float x) {',
        '    float s = 0.0;',
        '    for (int i = 0; i < 28; i++) {',
        '        float tau = (float(i) + 0.5) * 0.11219974;',
        '        s += cos(m * tau - x * sin(tau));',
        '    }',
        '    return s / 28.0;',
        '}'
      ].join('\n');

      PATTERN_MAIN.chladni = POLAR_PRELUDE.concat([
        '    // Circular Chladni plate: three drum modes (rings, 6-fold, 12-fold)',
        '    // with drifting wavenumbers and weights. Sand collects on the nodal',
        '    // lines where the summed vibration cancels.',
        '    float x = r * 2.2;',
        '    float aa = a + 0.08 * sin(t * 0.12);',
        '    float k1 = 9.0 + 5.0 * sin(t * 0.21);',
        '    float k2 = 11.0 + 6.0 * sin(t * 0.16 + 1.7);',
        '    float k3 = 14.0 + 6.0 * sin(t * 0.11 + 3.1);',
        '    float w1 = sin(t * 0.27);',
        '    float w2 = sin(t * 0.18 + 2.1);',
        '    float w3 = sin(t * 0.14 + 4.2);',
        '    float f = w1 * besselJ(0.0, k1 * x)',
        '            + w2 * cos(6.0 * aa) * besselJ(6.0, k2 * x)',
        '            + w3 * cos(12.0 * aa) * besselJ(12.0, k3 * x);',
        '    // Undo the 1/sqrt(x) Bessel decay so lines keep even weight outward.',
        '    f *= sqrt(1.0 + 12.0 * x) / (abs(w1) + abs(w2) + abs(w3) + 0.2);',
        '    float line = 1.0 - smoothstep(0.012, 0.03, abs(f));',
        '    // J_m is near-flat zero inside its first peak (kx < m); blank lines',
        '    // where the active modes are that weak instead of filling a blob.',
        '    float act = abs(w1) + abs(w2) * smoothstep(3.0, 6.5, k2 * x)',
        '              + abs(w3) * smoothstep(6.0, 12.5, k3 * x);',
        '    float live = smoothstep(0.15, 0.35, act / (abs(w1) + abs(w2) + abs(w3) + 1e-3));',
        '    // Dim wide halo dithers to a sparse stipple glow; offset so it is',
        '    // exactly 0 away from the lines.',
        '    float halo = 0.6 * max(exp(-abs(f) * 18.0) - 0.06, 0.0);',
        '    float val = 0.8 * clamp(line + halo, 0.0, 1.0) * live * smoothstep(0.01, 0.05, r);'
      ]).join('\n');

      // Two-mode plate for the paired Chladni patterns: x = normalized nodal
      // field, y = liveness (0 where both modes sit in their flat core).
      var CHLADNI_PAIR_GLSL = PATTERN_HELPERS.chladni + '\n' + [
        'vec2 chladniPlate(float x, float aa, float m1, float m2,',
        '                  float k1, float k2, float w1, float w2) {',
        '    float f = w1 * cos(m1 * aa) * besselJ(m1, k1 * x)',
        '            + w2 * cos(m2 * aa) * besselJ(m2, k2 * x);',
        '    float sw = abs(w1) + abs(w2) + 1e-3;',
        '    f *= sqrt(1.0 + 12.0 * x) / (sw + 0.2);',
        '    float act = abs(w1) * smoothstep(0.5 * m1 - 1.0, 1.05 * m1, k1 * x)',
        '              + abs(w2) * smoothstep(0.5 * m2 - 1.0, 1.05 * m2, k2 * x);',
        '    return vec2(f, smoothstep(0.15, 0.35, act / sw));',
        '}'
      ].join('\n');

      // Shared setup: plate A (rings + 6-fold) and plate B (6- + 12-fold,
      // offset 15 degrees), each drifting and counter-rotating on its own clock.
      var CHLADNI_PAIR_PRELUDE = POLAR_PRELUDE.concat([
        '    // Mode weights on the unit circle: the mix drifts through every',
        '    // ratio but never collapses to zero (which floods the screen).',
        '    float mixA = t * 0.21 + 1.2 * sin(t * 0.083);',
        '    float mixB = t * 0.17 + 2.0 + 1.2 * sin(t * 0.061);',
        '    float x = r * 2.2;',
        '    vec2 A = chladniPlate(x, a + 0.10 * sin(t * 0.12), 0.0, 6.0,',
        '        9.0 + 5.0 * sin(t * 0.21), 11.0 + 6.0 * sin(t * 0.16 + 1.7),',
        '        cos(mixA), sin(mixA));',
        '    vec2 B = chladniPlate(x, a + 0.2617994 - 0.14 * sin(t * 0.09), 6.0, 12.0,',
        '        10.0 + 6.0 * sin(t * 0.13 + 0.6), 15.0 + 6.0 * sin(t * 0.19 + 2.4),',
        '        cos(mixB), sin(mixB));',
        '    float lineA = (1.0 - smoothstep(0.012, 0.03, abs(A.x))) * A.y;',
        '    float lineB = (1.0 - smoothstep(0.012, 0.03, abs(B.x))) * B.y;',
        '    float center = smoothstep(0.01, 0.05, r);'
      ]);

      PATTERN_HELPERS.chladniknots = CHLADNI_PAIR_GLSL;
      PATTERN_MAIN.chladniknots = CHLADNI_PAIR_PRELUDE.concat([
        '    // Bright glowing knots where the two plates\' nodal lines cross,',
        '    // tied together by faint threads of both.',
        '    float near = exp(-(abs(A.x) + abs(B.x)) * 16.0);',
        '    float knot = smoothstep(0.35, 0.8, near);',
        '    float glow = 0.55 * max(exp(-(abs(A.x) + abs(B.x)) * 6.0) - 0.12, 0.0);',
        '    float threads = 0.36 * max(lineA, lineB);',
        '    float val = 0.8 * clamp(knot + glow + threads, 0.0, 1.0) * A.y * B.y * center;'
      ]).join('\n');

      PATTERN_HELPERS.spiderweb = CHLADNI_PAIR_GLSL;
      PATTERN_MAIN.spiderweb = [
        '    // Diamond blades where two Chladni plates cross, on a log-polar tunnel',
        '    // wall: one unmirrored tile per eighth of the circle (8-fold rotation).',
        '    vec2 p = cellPos - 0.5;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float r = length(p);',
        '    float s3 = atan(p.y, p.x) * 1.2732395;',
        '    float depth = -1.4 * log(r + 0.002) + t * 0.25;',
        '    vec2 v = vec2(fract(s3), abs(fract(depth * 0.35) * 2.0 - 1.0));',
        '    vec2 da = v - vec2(0.3 + 0.2 * sin(t * 0.071), 0.4 + 0.2 * sin(t * 0.053 + 1.0));',
        '    vec2 db = v - vec2(0.7 + 0.2 * sin(t * 0.061 + 2.0), 0.6 + 0.2 * sin(t * 0.083));',
        '    // Wrap the angular offset so each plate continues around the tile.',
        '    da.x = (da.x - floor(da.x + 0.5)) * 2.0;',
        '    db.x = (db.x - floor(db.x + 0.5)) * 2.0;',
        '    // Mode weights on the unit circle: the mix drifts through every',
        '    // ratio but never collapses to zero (which floods the screen).',
        '    float mixA = t * 0.21 + 1.2 * sin(t * 0.083);',
        '    float mixB = t * 0.17 + 2.0 + 1.2 * sin(t * 0.061);',
        '    // Plate A uses odd modes only, so it always has a nodal line to cross.',
        '    vec2 A = chladniPlate(length(da) * 0.35, atan(da.y, da.x) + 0.10 * sin(t * 0.12), 1.0, 3.0,',
        '        11.0 + 5.0 * sin(t * 0.21), 11.0 + 6.0 * sin(t * 0.16 + 1.7),',
        '        cos(mixA), sin(mixA));',
        '    vec2 B = chladniPlate(length(db) * 0.35, atan(db.y, db.x) - 0.14 * sin(t * 0.09), 2.0, 5.0,',
        '        10.0 + 6.0 * sin(t * 0.13 + 0.6), 15.0 + 6.0 * sin(t * 0.19 + 2.4),',
        '        cos(mixB), sin(mixB));',
        '    // L1 distance to both nodal lines: diamond level sets that stretch',
        '    // into swept blades where the lines cross at shallow angles.',
        '    float l1 = abs(A.x) + abs(B.x);',
        '    float blade = 1.0 - smoothstep(0.11, 0.16, l1);',
        '    float val = 0.75 * blade * A.y * B.y * smoothstep(0.0, 0.12, r);'
      ].join('\n');

      PATTERN_MAIN.moirerose = POLAR_PRELUDE.concat([
        '    // Two same-handed log-spiral gratings, 6 spokes apart, with drifting',
        '    // pitch. Only overlaps light; near-parallel lines overlap in long',
        '    // dashes, so the beat draws 6-fold spiral petals that keep reshaping.',
        '    float lr = log(max(r, 1e-3));',
        '    float p1 = 9.0 * sin(t * 0.15);',
        '    float p2 = 9.0 * sin(t * 0.11 + 2.0);',
        '    float g1 = sin(a * 42.0 + lr * (18.0 + p1) + t * 0.95);',
        '    float g2 = sin(a * 48.0 + lr * (18.0 + p2) + t * 0.70);',
        '    float l1 = smoothstep(0.55, 0.95, g1);',
        '    float l2 = smoothstep(0.55, 0.95, g2);',
        '    float ring = smoothstep(0.55, 1.0, sin(lr * 6.0 - t * 1.1 + 2.0 * sin(a * 6.0 + t * 0.22)));',
        '    float fade = smoothstep(0.03, 0.15, r);',
        '    float val = 0.8 * l1 * l2 * (0.5 + 0.5 * ring) * fade;'
      ]).join('\n');

      // Wave noise: each lattice corner emits a plane wave along a hashed,
      // slowly turning direction; the four waves blend with a quintic fade.
      PATTERN_HELPERS.wavecolumns = [
        'float wcHash(vec2 p) {',
        '    return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);',
        '}',
        'float wcWave(vec2 cell, vec2 off, float tm) {',
        '    float h = wcHash(cell);',
        '    float ang = h * 6.2831853 + tm * (h - 0.5);',
        '    return sin(dot(vec2(cos(ang), sin(ang)), off) * 4.2 + h * 40.0 + tm);',
        '}',
        'float waveNoise(vec2 p, float tm) {',
        '    vec2 i = floor(p);',
        '    vec2 f = fract(p);',
        '    vec2 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);',
        '    float a = wcWave(i,               f,               tm);',
        '    float b = wcWave(i + vec2(1, 0), f - vec2(1, 0), tm);',
        '    float c = wcWave(i + vec2(0, 1), f - vec2(0, 1), tm);',
        '    float d = wcWave(i + vec2(1, 1), f - vec2(1, 1), tm);',
        '    return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);',
        '}',
        '// Left edge of column k, jittered so column widths vary 0.15x to 1.85x.',
        'float wcEdge(float k) {',
        '    return k + 0.85 * (wcHash(vec2(k, 7.3)) - 0.5);',
        '}'
      ].join('\n');
      PATTERN_HELPERS.wavecolumnspacked = PATTERN_HELPERS.wavecolumns;

      // Evenly spaced columns with gutters, or packed random-width columns.
      var WAVE_COLUMNS_EVEN = [
        '    float id = floor(cols);',
        '    float fx = fract(cols);'
      ];
      var WAVE_COLUMNS_PACKED = [
        '    float k = floor(cols);',
        '    float id = cols < wcEdge(k) ? k - 1.0 : (cols >= wcEdge(k + 1.0) ? k + 1.0 : k);',
        '    float left = wcEdge(id);',
        '    float fx = (cols - left) / (wcEdge(id + 1.0) - left);'
      ];

      function waveColumnsMain(packed) {
        return [
        '    // Vertical strips of wave-noise gradient; each strip scrolls up or',
        '    // down at its own speed.',
        '    vec2 p = cellPos;',
        '    p.x *= u_resolution.x / u_resolution.y;',
        '    float cols = p.x * 11.0;'
        ].concat(packed ? WAVE_COLUMNS_PACKED : WAVE_COLUMNS_EVEN, [
        '    float h1 = fract(sin(id * 12.9898 + 4.1) * 43758.5453);',
        '    float h2 = fract(sin(id * 78.233 + 1.7) * 43758.5453);',
        '    float dir = h1 < 0.5 ? -1.0 : 1.0;',
        '    float speed = 0.25 + 0.75 * h2;',
        '    // Per-column tilt and bow so band edges slant or arch, not run flat.',
        '    float h3 = fract(sin(id * 39.425 + 2.9) * 43758.5453);',
        '    float h4 = fract(sin(id * 63.71 + 0.3) * 43758.5453);',
        '    float cx = fx - 0.5;',
        '    float shape = (h3 * 2.0 - 1.0) * 0.9 * cx + (h4 * 2.0 - 1.0) * 1.6 * cx * cx;',
        '    // Offset by column id so neighbors sample unrelated noise.',
        '    vec2 q = vec2(id * 2.37 + fx * 0.6, p.y * 2.2 + shape + dir * speed * t);',
        '    float n = 0.65 * waveNoise(q, t * 0.6) + 0.35 * waveNoise(q * 2.1 + 5.3, t * 0.9);',
        '    // Stretched so noise peaks reach 1.0 and hit the last palette stop.',
        '    float grad = clamp(0.5 + 0.75 * n, 0.0, 1.0);'
        ], packed ? [
        '    float val = grad;'
        ] : [
        '    // Gutters hit exactly 0 so the Bayer threshold-0 cell stays dark.',
        '    float gutter = smoothstep(0.04, 0.12, fx) * smoothstep(0.04, 0.12, 1.0 - fx);',
        '    float val = grad * gutter;'
        ]).join('\n');
      }

      PATTERN_MAIN.wavecolumns = waveColumnsMain(false);
      PATTERN_MAIN.wavecolumnspacked = waveColumnsMain(true);


      // --- Full-screen noise patterns (no tunnel fold) ---
      var PLANE_PRELUDE = [
        '    vec2 p = cellPos;',
        '    p.x *= u_resolution.x / u_resolution.y;'
      ];

      PATTERN_MAIN.worley = PLANE_PRELUDE.concat([
        '    // Worley F1: each cell glows from its drifting feature point, with',
        '    // a per-cell brightness so neighboring bubbles stay distinct.',
        '    vec4 vc = vorCell(p * 5.0, t * 0.9, 2.0);',
        '    float glow = 1.0 - smoothstep(0.0, 0.8, vc.y);',
        '    float val = 0.95 * glow * (0.6 + 0.4 * vc.z);'
      ]).join('\n');

      PATTERN_MAIN.worleyseams = PLANE_PRELUDE.concat([
        '    // Worley F2 - F1: only the seams between cells are lit, like',
        '    // cracked mud; the interiors hit exactly 0 so the ground stays black.',
        '    float e = vorEdge(p * 6.0, t * 0.9, 2.0);',
        '    float core = 1.0 - smoothstep(0.0, 0.10, e);',
        '    float halo = max(exp(-e * 40.0) - 0.02, 0.0);',
        '    float val = 0.72 * clamp(core + 0.5 * halo, 0.0, 1.0);'
      ]).join('\n');

      PATTERN_MAIN.worleytiles = PLANE_PRELUDE.concat([
        '    // Flat per-cell tiles with dark grout; the Minkowski exponent drifts',
        '    // so the tiles morph from diamonds (1) through round to squares.',
        '    float k = 2.5 + 1.5 * sin(t * 0.3);',
        '    vec4 vc = vorCell(p * 6.0, t * 0.7, k);',
        '    float plateau = smoothstep(0.02, 0.30, vc.x);',
        '    float val = plateau * (0.3 + 0.55 * vc.z);'
      ]).join('\n');

      PATTERN_HELPERS.lavalamp = [
        '// Smooth Voronoi F1: exponential soft-min over the neighborhood, so',
        '// nearby cells melt together instead of meeting at a hard seam.',
        'float smoothF1(vec2 x, float tm, float sharp) {',
        '    vec2 n = floor(x);',
        '    vec2 f = fract(x);',
        '    float res = 0.0;',
        '    for (int j = -1; j <= 1; j++) {',
        '        for (int i = -1; i <= 1; i++) {',
        '            vec2 g = vec2(float(i), float(j));',
        '            vec2 o = 0.5 + 0.5 * sin(tm + 6.2831853 * vorHash(n + g));',
        '            res += exp(-sharp * length(g + o - f));',
        '        }',
        '    }',
        '    return -log(res) / sharp;',
        '}'
      ].join('\n');

      PATTERN_MAIN.lavalamp = PLANE_PRELUDE.concat([
        '    // Smooth-min Worley blobs that merge and split as their feature',
        '    // points drift; outside the blobs the ground is exactly 0.',
        '    float d = smoothF1(p * 3.5, t * 0.8, 8.0);',
        '    float blob = 1.0 - smoothstep(0.30, 0.40, d);',
        '    float core = 1.0 - smoothstep(-0.2, 0.38, d);',
        '    float val = blob * (0.5 + 0.45 * core);'
      ]).join('\n');

      PATTERN_MAIN.ridged = PLANE_PRELUDE.concat([
        '    // Ridged multifractal on its own: bright ridgelines over a black',
        '    // ground, evolving through the third noise axis instead of scrolling.',
        '    float ridge = ridgedMF(vec3(p * 2.6, t * 0.25));',
        '    float vein = clamp((ridge - 0.42) / 0.46, 0.0, 1.0);',
        '    float val = 0.86 * pow(vein, 1.8);'
      ]).join('\n');

      PATTERN_MAIN.ridgedpulse = PLANE_PRELUDE.concat([
        '    // Ridged veins with signals firing through them: sharp wavefronts',
        '    // from a slow phase field sweep across, lit only where a vein exists.',
        '    float ridge = ridgedMF(vec3(p * 2.6, t * 0.12));',
        '    float vein = clamp((ridge - 0.42) / 0.46, 0.0, 1.0);',
        '    float phase = gNoise(vec3(p * 0.9, t * 0.05)) * 22.0 + ridge * 3.0;',
        '    float pulse = pow(0.5 + 0.5 * sin(phase - t * 2.2), 6.0);',
        '    float val = pow(vein, 1.4) * (0.58 + 0.28 * pulse);'
      ]).join('\n');

      PATTERN_HELPERS.billow = [
        '// Billow fBm: summed abs(noise) octaves; the zero crossings fold into',
        '// dark creases between puffy rounded lobes.',
        'float billowFbm(vec3 p) {',
        '    float sum = 0.0;',
        '    float norm = 0.0;',
        '    float amp = 1.0;',
        '    for (int i = 0; i < 5; i++) {',
        '        sum += abs(gNoise(p)) * amp;',
        '        norm += amp;',
        '        amp *= 0.5;',
        '        p = p * 2.03 + vec3(17.1, 9.2, 3.7);',
        '    }',
        '    return sum / norm;',
        '}'
      ].join('\n');

      PATTERN_MAIN.billow = PLANE_PRELUDE.concat([
        '    // Billowing cloud lobes; the creases drop to exactly 0.',
        '    float b = billowFbm(vec3(p * 2.2, t * 0.2));',
        '    float val = 0.9 * clamp((b - 0.06) * 3.2, 0.0, 1.0);'
      ]).join('\n');

      PATTERN_HELPERS.flow = [
        'float flowHash(vec2 p) {',
        '    return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);',
        '}',
        '// Lattice gradient spun by rot, clockwise or counter per lattice point.',
        'float flowGrad(vec2 cell, vec2 delta, float rot) {',
        '    float h = flowHash(cell);',
        '    float a = 6.2831853 * h + (h > 0.5 ? rot : -rot);',
        '    return dot(vec2(cos(a), sin(a)), delta);',
        '}',
        '// Flow noise: gradient noise whose gradients rotate in place over time.',
        'float flowNoise(vec2 x, float rot) {',
        '    vec2 i = floor(x);',
        '    vec2 f = fract(x);',
        '    vec2 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);',
        '    float n00 = flowGrad(i,               f,               rot);',
        '    float n10 = flowGrad(i + vec2(1, 0), f - vec2(1, 0), rot);',
        '    float n01 = flowGrad(i + vec2(0, 1), f - vec2(0, 1), rot);',
        '    float n11 = flowGrad(i + vec2(1, 1), f - vec2(1, 1), rot);',
        '    return mix(mix(n00, n10, u.x), mix(n01, n11, u.x), u.y);',
        '}',
        '// Each octave spins faster and is displaced by the one below it, a',
        '// cheap stand-in for advection.',
        'float flowFbm(vec2 p, float t) {',
        '    float sum = 0.0;',
        '    float amp = 0.5;',
        '    for (int i = 0; i < 5; i++) {',
        '        float n = flowNoise(p, t * (0.6 + 0.5 * float(i)));',
        '        sum += n * amp;',
        '        p = p * 2.03 + vec2(n, -n) * 0.9 + vec2(5.3, 1.7);',
        '        amp *= 0.5;',
        '    }',
        '    return sum;',
        '}'
      ].join('\n');

      PATTERN_MAIN.flow = PLANE_PRELUDE.concat([
        '    // Churning liquid: the field swirls in place instead of scrolling.',
        '    float n = flowFbm(p * 3.0, t);',
        '    float val = 0.9 * clamp(0.45 + n * 2.6, 0.0, 1.0);'
      ]).join('\n');

      // --- Shader assembly: shared header, gated helper libs, pattern body. ---
      function buildFragShader(patternKey) {
        var src = '#version 300 es\nprecision highp float;\n';
        src += 'uniform float u_time;\nuniform vec2 u_resolution;\nuniform vec3 u_accent;\nuniform vec3 u_palette[4];\n';
        src += 'out vec4 fragColor;\n\n';
        src += BAYER_GLSL + '\n\n';
        if (NEEDS_VORONOI[patternKey]) src += VORONOI_GLSL + '\n\n';
        if (NEEDS_NOISE[patternKey]) src += NOISE_GLSL + '\n\n';
        if (PATTERN_HELPERS[patternKey]) src += PATTERN_HELPERS[patternKey] + '\n\n';
        src += 'void main() {\n';
        src += '    vec2 uv = gl_FragCoord.xy / u_resolution;\n';
        src += '    float t = u_time * 0.4;\n';
        src += '    float cellSize = max(2.0, floor(min(u_resolution.x, u_resolution.y) / 650.0));\n';
        src += '    vec2 cellUv = floor(gl_FragCoord.xy / cellSize) * cellSize;\n';
        src += '    vec2 cellPos = cellUv / u_resolution;\n\n';
        src += PATTERN_MAIN[patternKey] + '\n\n';
        src += '    val = val * val;\n';
        src += '    float threshold = bayer8(gl_FragCoord.xy / cellSize);\n';
        src += '    bool on = val > threshold;\n';
        src += '    if (!on) { fragColor = vec4(0.0, 0.0, 0.0, 1.0); return; }\n\n';
        src += '    // Color from palette - smooth cubic interpolation\n';
        src += '    float pos = clamp(val, 0.0, 1.0) * 3.0;\n';
        src += '    float frac = smoothstep(0.0, 1.0, fract(pos));\n';
        src += '    int ci = int(min(floor(pos), 2.0));\n';
        src += '    vec3 colA = (ci == 0) ? u_palette[0] : (ci == 1) ? u_palette[1] : u_palette[2];\n';
        src += '    vec3 colB = (ci == 0) ? u_palette[1] : (ci == 1) ? u_palette[2] : u_palette[3];\n';
        src += '    vec3 col = mix(colA, colB, frac);\n';
        src += '    fragColor = vec4(col * 0.78, 1.0);\n';
        src += '}\n';
        return src;
      }

      // Field-only variant for modes that sample a pattern per grid cell: one
      // fragment per cell (u_cell screen px wide), squared value in red.
      // u_resolution is aliased to the screen size so aspect math still holds.
      function buildFieldShader(patternKey) {
        var src = '#version 300 es\nprecision highp float;\n';
        src += 'uniform float u_time;\nuniform vec2 u_screen;\nuniform float u_cell;\n';
        src += '#define u_resolution u_screen\n';
        src += 'out vec4 fragColor;\n\n';
        if (NEEDS_VORONOI[patternKey]) src += VORONOI_GLSL + '\n\n';
        if (NEEDS_NOISE[patternKey]) src += NOISE_GLSL + '\n\n';
        if (PATTERN_HELPERS[patternKey]) src += PATTERN_HELPERS[patternKey] + '\n\n';
        src += 'void main() {\n';
        src += '    float t = u_time * 0.4;\n';
        src += '    vec2 cellUv = (floor(gl_FragCoord.xy) + 0.5) * u_cell;\n';
        src += '    vec2 cellPos = cellUv / u_screen;\n';
        src += '    vec2 uv = cellPos;\n\n';
        src += PATTERN_MAIN[patternKey] + '\n\n';
        src += '    fragColor = vec4(clamp(val * val, 0.0, 1.0), 0.0, 0.0, 1.0);\n';
        src += '}\n';
        return src;
      }

      // Shared with other screensaver modes that reuse the GL Dither patterns.
      window.ssDitherFields = {
        has: function (patternKey) { return !!PATTERN_MAIN[patternKey]; },
        buildFieldShader: buildFieldShader
      };

      // --- Instance management ---
      var instance = null;
      var compiledPattern = null;
      // Random time offset chosen on each activation so the field opens on a
      // different frame every time instead of always starting at t = 0.
      var timeSeed = 0;
      var startMs = 0;

      function glDitherInit() {
        timeSeed = Math.random() * 1000;
        startMs = performance.now();
        var glCanvas = ssGetGLCanvas();
        glCanvas.width = window.innerWidth;
        glCanvas.height = window.innerHeight;
        var patternKey = (window.__ss && window.__ss.ditherPattern) || 'trig';
        if (!PATTERN_MAIN[patternKey]) patternKey = 'trig';

        if (!instance || !instance.gl || instance.gl.isContextLost() || compiledPattern !== patternKey) {
          var frag = buildFragShader(patternKey);
          instance = HyperGL.create({
            target: glCanvas,
            fragment: frag,
            loop: false
          });
          compiledPattern = patternKey;
        } else {
          instance.resize();
        }
      }

      function glDitherDraw() {
        // Hot-swap if pattern changed while active
        var patternKey = (window.__ss && window.__ss.ditherPattern) || 'trig';
        if (!PATTERN_MAIN[patternKey]) patternKey = 'trig';
        if (compiledPattern !== patternKey) {
          var glCanvas = ssGetGLCanvas();
          var frag = buildFragShader(patternKey);
          instance = HyperGL.create({
            target: glCanvas,
            fragment: frag,
            loop: false
          });
          compiledPattern = patternKey;
        }
        if (instance) instance.render(timeSeed + (performance.now() - startMs) / 1000);
      }

      function glDitherResize() {
        if (instance) instance.resize();
      }

      function glDitherCleanup() {
        // Keep context alive for re-activation
      }

      function glDitherPreview(ctx, w, h) {
        var accent = ssGetAccent();
        var rgb = ssHexToRgb(accent);
        var imgData = ctx.createImageData(w, h);
        var data = imgData.data;
        var cell = Math.max(2, Math.floor(Math.min(w, h) / 130));
        var bayer = [
          [0, 32, 8, 40, 2, 34, 10, 42],
          [48, 16, 56, 24, 50, 18, 58, 26],
          [12, 44, 4, 36, 14, 46, 6, 38],
          [60, 28, 52, 20, 62, 30, 54, 22],
          [3, 35, 11, 43, 1, 33, 9, 41],
          [51, 19, 59, 27, 49, 17, 57, 25],
          [15, 47, 7, 39, 13, 45, 5, 37],
          [63, 31, 55, 23, 61, 29, 53, 21]
        ];
        var cols = Math.ceil(w / cell);
        var rows = Math.ceil(h / cell);
        for (var row = 0; row < rows; row++) {
          for (var col = 0; col < cols; col++) {
            var px = col * cell;
            var py = row * cell;
            var dx = (px - w * 0.5) / w;
            var dy = (py - h * 0.5) / h;
            var dist = Math.sqrt(dx * dx + dy * dy);
            var val = 0.5 + 0.5 * Math.sin(dist * 6);
            val = val * val;
            var threshold = bayer[row & 7][col & 7] / 64;
            var on = val > threshold;
            for (var sy = 0; sy < cell && py + sy < h; sy++) {
              for (var sx = 0; sx < cell && px + sx < w; sx++) {
                var idx = ((py + sy) * w + (px + sx)) * 4;
                data[idx] = on ? rgb.r : 0;
                data[idx + 1] = on ? rgb.g : 0;
                data[idx + 2] = on ? rgb.b : 0;
                data[idx + 3] = on ? 200 : 0;
              }
            }
          }
        }
        ctx.fillStyle = "#000";
        ctx.fillRect(0, 0, w, h);
        ctx.putImageData(imgData, 0, 0);
      }

      ssModes['gl-dither'] = {
        init: glDitherInit,
        draw: glDitherDraw,
        resize: glDitherResize,
        cleanup: glDitherCleanup,
        preview: glDitherPreview,
        gl: true,
        meta: { name: "GL Dither", icon: "scan-line", desc: "Bayer dither on the GPU - silky smooth at any resolution" }
      };
    })();
