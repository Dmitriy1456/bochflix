/**
 * ==============================================================================
 * BOCHFLIX — MONOCHROME DOT WAVE BACKGROUND (dot-wave-bg.js)
 * ==============================================================================
 * Рисует спокойную сетку белых точек на чистом чёрном фоне (#000000):
 * - Одна большая плавная волна проходит от левого верхнего угла к правому нижнему.
 * - По мере прохождения волны деликатно меняются прозрачность и размер точек.
 * - Автоматически ставится на паузу при скрытии вкладки и уважает reduced-motion.
 */
(function (global) {
    'use strict';

    const DESKTOP_SPACING = 30;
    const MOBILE_SPACING = 26;
    const CYCLE_SECONDS = 8.5;
    const WAVE_HALF_WIDTH = 0.38;
    const SWEEP_START = -0.4;
    const SWEEP_SPAN = 1.8;

    const MIN_ALPHA = 0.045;
    const MAX_ALPHA = 0.16;
    const MIN_RADIUS = 0.9;
    const MAX_RADIUS = 1.45;

    let canvas = null;
    let ctx = null;
    let width = 0;
    let height = 0;
    let dpr = 1;
    let spacing = DESKTOP_SPACING;
    let rafId = null;
    let startTs = 0;
    let lastDrawTs = 0;
    let resizeRaf = null;
    let reducedMotion = false;
    const MOBILE_FRAME_INTERVAL_MS = 42; // ~24 FPS на мобильных для снижения нагрузки на CPU во время загрузки/скролла

    function isInsideIframe() {
        try {
            return global.self !== global.top;
        } catch (_) {
            return true;
        }
    }

    function updateSize() {
        if (!canvas || !ctx) return;
        width = Math.max(1, global.innerWidth || document.documentElement.clientWidth || 1);
        height = Math.max(1, global.innerHeight || document.documentElement.clientHeight || 1);
        dpr = Math.min(global.devicePixelRatio || 1, width <= 767 ? 1.5 : 2);
        spacing = width <= 767 ? MOBILE_SPACING : DESKTOP_SPACING;

        canvas.width = Math.round(width * dpr);
        canvas.height = Math.round(height * dpr);
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function drawFrame(elapsedSec) {
        if (!ctx || width <= 0 || height <= 0) return;

        ctx.clearRect(0, 0, width, height);

        const offset = spacing * 0.5;
        const diagSpan = Math.max(width + height, 1);
        const progress = ((elapsedSec % CYCLE_SECONDS) + CYCLE_SECONDS) % CYCLE_SECONDS / CYCLE_SECONDS;
        const waveCenter = SWEEP_START + progress * SWEEP_SPAN;

        for (let y = offset; y < height + spacing * 0.25; y += spacing) {
            for (let x = offset; x < width + spacing * 0.25; x += spacing) {
                const u = (x + y) / diagSpan;
                const dist = Math.abs(u - waveCenter) / WAVE_HALF_WIDTH;

                let pulse = 0;
                if (dist < 1) {
                    pulse = 0.5 * (1 + Math.cos(Math.PI * dist));
                }

                const alpha = MIN_ALPHA + pulse * (MAX_ALPHA - MIN_ALPHA);
                const radius = MIN_RADIUS + pulse * (MAX_RADIUS - MIN_RADIUS);

                ctx.fillStyle = `rgba(255, 255, 255, ${alpha.toFixed(3)})`;
                ctx.beginPath();
                ctx.arc(x, y, radius, 0, Math.PI * 2);
                ctx.fill();
            }
        }
    }

    function tick(now) {
        if (document.hidden || reducedMotion) {
            rafId = null;
            return;
        }
        if (!startTs) startTs = now;
        if (width <= 767 && lastDrawTs && (now - lastDrawTs) < MOBILE_FRAME_INTERVAL_MS) {
            rafId = global.requestAnimationFrame(tick);
            return;
        }
        lastDrawTs = now;
        const elapsedSec = (now - startTs) / 1000;
        drawFrame(elapsedSec);
        rafId = global.requestAnimationFrame(tick);
    }

    function startLoop() {
        if (reducedMotion) {
            drawFrame(CYCLE_SECONDS * 0.5);
            return;
        }
        if (rafId === null && !document.hidden) {
            rafId = global.requestAnimationFrame(tick);
        }
    }

    function stopLoop() {
        if (rafId !== null) {
            global.cancelAnimationFrame(rafId);
            rafId = null;
        }
    }

    function scheduleResize() {
        if (resizeRaf !== null) return;
        resizeRaf = global.requestAnimationFrame(() => {
            resizeRaf = null;
            updateSize();
            if (reducedMotion || document.hidden) {
                drawFrame(CYCLE_SECONDS * 0.5);
            }
        });
    }

    function initDotWave() {
        if (isInsideIframe() || !document.body || document.getElementById('bfDotWaveCanvas')) {
            return;
        }

        const motionQuery = global.matchMedia ? global.matchMedia('(prefers-reduced-motion: reduce)') : null;
        reducedMotion = Boolean(motionQuery && motionQuery.matches);

        document.body.classList.add('bf-dot-wave-page');

        canvas = document.createElement('canvas');
        canvas.id = 'bfDotWaveCanvas';
        canvas.className = 'bf-dot-wave-canvas';
        canvas.setAttribute('aria-hidden', 'true');

        ctx = canvas.getContext('2d', { alpha: true });
        if (!ctx) return;

        document.body.insertBefore(canvas, document.body.firstChild);
        updateSize();

        global.addEventListener('resize', scheduleResize, { passive: true });
        document.addEventListener('visibilitychange', () => {
            if (document.hidden) {
                stopLoop();
            } else {
                startLoop();
            }
        });

        if (motionQuery && typeof motionQuery.addEventListener === 'function') {
            motionQuery.addEventListener('change', (event) => {
                reducedMotion = Boolean(event.matches);
                if (reducedMotion) {
                    stopLoop();
                    drawFrame(CYCLE_SECONDS * 0.5);
                } else {
                    startLoop();
                }
            });
        }

        startLoop();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initDotWave);
    } else {
        initDotWave();
    }
})(window);
