/* One bounded native-only render sample. No text, messages, URLs or contacts. */
(function () {
  'use strict';
  let started = false;
  const finite = value => Number.isFinite(value) ? value : null;
  function memory() {
    const heap = performance.memory;
    return heap ? {
      used: finite(heap.usedJSHeapSize), total: finite(heap.totalJSHeapSize), limit: finite(heap.jsHeapSizeLimit),
    } : null;
  }
  function snapshot() {
    const robot = document.querySelector('.pet-art .little-friend .tt-head') || document.querySelector('.pet-art .robot');
    const eyes = document.querySelector('.pet-art .bot-eyes');
    const style = robot ? getComputedStyle(robot) : null;
    const eyeStyle = eyes ? getComputedStyle(eyes) : null;
    const animations = document.getAnimations();
    const current = document.querySelector('.pet-app');
    return {
      heap: memory(), nodes: document.getElementsByTagName('*').length,
      images: document.images.length, animations: animations.length,
      running: animations.filter(animation => animation.playState === 'running').length,
      idle_hz: document.querySelector('.pet-art .resting img.idle-loop')?.offsetWidth ? 20 : 0,
      reduced_motion: matchMedia('(prefers-reduced-motion: reduce)').matches,
      visible: document.visibilityState === 'visible',
      mode: ['collapsed', 'menu', 'panel'].find(mode => current?.classList.contains('mode-' + mode)) || 'unknown',
      viewport: [innerWidth, innerHeight, devicePixelRatio],
      robot_animation: style?.animationName || 'none', eyes_animation: eyeStyle?.animationName || 'none',
    };
  }
  function start() {
    if (started || !document.querySelector('.pet-app') ||
        typeof window.pywebview?.api?.report_pet_diagnostics !== 'function') return;
    started = true;
    const before = snapshot(), intervals = [];
    let first = null, previous = null, frame = null, completed = false;
    const finish = reason => {
      if (completed) return;
      completed = true;
      cancelAnimationFrame(frame); clearTimeout(deadline);
      const sorted = intervals.slice().sort((a, b) => a - b);
      const quantile = value => sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * value))] : null;
      const report = {
        version: 1, reason, before, after: snapshot(), frames: intervals.length,
        elapsed_ms: finite(first === null || previous === null ? 0 : previous - first),
        median_ms: finite(quantile(.5)), p95_ms: finite(quantile(.95)), max_ms: finite(sorted.at(-1)),
        over_33ms: intervals.filter(value => value > 33.4).length,
        over_50ms: intervals.filter(value => value > 50).length,
      };
      window.pywebview.api.report_pet_diagnostics(report).catch(() => {});
    };
    const tick = timestamp => {
      if (completed) return;
      if (first === null) first = timestamp;
      if (previous !== null) intervals.push(timestamp - previous);
      previous = timestamp;
      if (timestamp - first >= 10000) finish('complete');
      else frame = requestAnimationFrame(tick);
    };
    const deadline = setTimeout(() => finish('timeout'), 15000);
    frame = requestAnimationFrame(tick);
  }
  window.addEventListener('pywebviewready', start, { once: true });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
