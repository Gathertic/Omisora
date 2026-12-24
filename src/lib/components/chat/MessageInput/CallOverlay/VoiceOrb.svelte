<script lang="ts">
	import { onMount } from 'svelte';

	// Omisora aurora palette per call state (DESIGN-RESEARCH.md section 8.1):
	// teal-cyan -> sky -> violet -> magenta-rose, amber while thinking.
	type VoiceOrbState =
		| 'connecting'
		| 'listening'
		| 'user-speaking'
		| 'thinking'
		| 'speaking'
		| 'interrupted'
		| 'muted'
		| 'error'
		| 'ended';

	let {
		level = 0,
		muted = false,
		speaking = false,
		state = 'listening'
	}: { level?: number; muted?: boolean; speaking?: boolean; state?: VoiceOrbState } = $props();
	let canvas: HTMLCanvasElement;
	let refresh = () => {};

	$effect(() => {
		level;
		muted;
		speaking;
		state;
		refresh();
	});

	onMount(() => {
		const gl = canvas.getContext('webgl', {
			alpha: true,
			antialias: false,
			premultipliedAlpha: false
		});
		if (!gl) return;

		const vertex = gl.createShader(gl.VERTEX_SHADER)!;
		const fragment = gl.createShader(gl.FRAGMENT_SHADER)!;
		const program = gl.createProgram()!;
		const buffer = gl.createBuffer()!;
		const dispose = () => {
			gl.deleteBuffer(buffer);
			gl.deleteProgram(program);
			gl.deleteShader(vertex);
			gl.deleteShader(fragment);
		};

		gl.shaderSource(
			vertex,
			`
			attribute vec2 position;
			varying vec2 uv;
			void main() { uv = position; gl_Position = vec4(position, 0.0, 1.0); }
		`
		);
		gl.shaderSource(
			fragment,
			`
			precision highp float;
			varying vec2 uv;
			uniform float time;
			uniform float energy;
			uniform float speech;
			uniform float dark;
			uniform vec3 colorLow;
			uniform vec3 colorHigh;

			uniform float resolution;

			// Smooth, evolving material coordinates on a sphere. No image textures.
			float material(vec3 p) {
				float t = time * 0.34;
				vec3 warp = vec3(
					sin(p.y * 2.1 + p.z * 1.3 + t),
					sin(p.z * 2.3 - p.x * 1.2 - t * 0.8),
					sin(p.x * 1.8 + p.y * 1.4 + t * 0.65)
				);
				vec3 q = p + (0.38 + speech * 0.05 + energy * (0.12 + speech * 0.08)) * warp;
				return sin(q.y * 2.2 + q.x * 1.5 + t * 0.3)
					+ 0.28 * sin(q.x * 3.2 - q.z * 2.4 - t * 0.7);
			}

			void main() {
				float r = length(uv);
				float edge = 0.94;
				float alpha = 1.0 - smoothstep(edge - 2.0 / resolution, edge, r);
				if (alpha <= 0.0) { gl_FragColor = vec4(0.0); return; }

				vec2 xy = uv / edge;
				vec3 p = vec3(xy, sqrt(max(0.0, 1.0 - dot(xy, xy))));
				float field = material(p);
				float e = 0.004;
				vec3 gradient = vec3(
					material(p + vec3(e, 0.0, 0.0)),
					material(p + vec3(0.0, e, 0.0)),
					material(p + vec3(0.0, 0.0, e))
				) - field;
				gradient /= e;
				// Tangential displacement changes the lighting without distorting the silhouette.
				vec3 tangent = gradient - p * dot(gradient, p);
				float crease = exp(-field * field * 2.0);
				vec3 n = normalize(p - tangent * crease * (0.10 + energy * 0.03));
				vec3 light = normalize(vec3(0.55, 0.9, 1.4));
				float diffuse = max(dot(n, light), 0.0);
				float fill = max(dot(n, normalize(vec3(-1.0, 0.15, 0.8))), 0.0);
				float highlight = pow(max(dot(n, normalize(light + vec3(0.0, 0.0, 1.0))), 0.0), 8.0);
				float flow = smoothstep(-0.95, 0.95, field);
				// Aurora state colours; slightly deeper in light theme for contrast.
				vec3 low = colorLow * mix(0.72, 1.0, dark);
				vec3 high = colorHigh * mix(0.82, 1.08, dark);
				float emphasis = speech * (0.35 + 0.20 * energy);
				low *= 1.0 - 0.18 * emphasis;
				high += vec3(0.08) * emphasis;
				vec3 base = mix(low, high, flow);
				vec3 color = base * (0.62 + 0.34 * diffuse + 0.08 * fill + 0.18 * energy);
				color += vec3(0.05 + 0.03 * emphasis) * highlight;
				color = pow(color, vec3(1.0 / 2.2));
				gl_FragColor = vec4(color, alpha);
			}

		`
		);
		gl.compileShader(vertex);
		gl.compileShader(fragment);
		gl.attachShader(program, vertex);
		gl.attachShader(program, fragment);
		gl.linkProgram(program);
		if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
			dispose();
			return;
		}

		gl.useProgram(program);
		gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
		gl.bufferData(
			gl.ARRAY_BUFFER,
			new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]),
			gl.STATIC_DRAW
		);
		const position = gl.getAttribLocation(program, 'position');
		gl.enableVertexAttribArray(position);
		gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
		const timeUniform = gl.getUniformLocation(program, 'time');
		const energyUniform = gl.getUniformLocation(program, 'energy');
		const speechUniform = gl.getUniformLocation(program, 'speech');
		const darkUniform = gl.getUniformLocation(program, 'dark');
		const colorLowUniform = gl.getUniformLocation(program, 'colorLow');
		const colorHighUniform = gl.getUniformLocation(program, 'colorHigh');
		const resolutionUniform = gl.getUniformLocation(program, 'resolution');
		// [low, high] RGB per state; crossfaded in the draw loop.
		const palettes: Record<VoiceOrbState, [number[], number[]]> = {
			connecting: [
				[0.39, 0.45, 0.55],
				[0.58, 0.64, 0.72]
			],
			listening: [
				[0.05, 0.62, 0.55],
				[0.22, 0.74, 0.97]
			],
			'user-speaking': [
				[0.08, 0.9, 0.77],
				[0.51, 0.55, 0.97]
			],
			thinking: [
				[0.42, 0.31, 0.91],
				[0.98, 0.75, 0.14]
			],
			speaking: [
				[0.22, 0.74, 0.97],
				[0.96, 0.45, 0.71]
			],
			interrupted: [
				[0.85, 0.95, 1.0],
				[0.08, 0.9, 0.77]
			],
			muted: [
				[0.45, 0.5, 0.56],
				[0.64, 0.68, 0.74]
			],
			error: [
				[0.78, 0.28, 0.28],
				[0.98, 0.57, 0.24]
			],
			ended: [
				[0.45, 0.5, 0.56],
				[0.64, 0.68, 0.74]
			]
		};
		let shownLow = [...palettes[state][0]];
		let shownHigh = [...palettes[state][1]];
		const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
		let frame = 0;
		let lastTime = 0;
		let elapsed = 0;
		let amplitude = 0;
		let speech = 0;
		let disposed = false;

		const draw = (now: number) => {
			frame = 0;
			if (disposed || gl.isContextLost() || document.hidden) return;
			const delta = lastTime ? Math.min((now - lastTime) / 1000, 0.05) : 0;
			lastTime = now;
			const still =
				state === 'muted' || state === 'error' || state === 'ended' || (muted && !speaking);
			const active = !still && !reducedMotion.matches;
			// Thinking/connecting have no audio level: a gentle synthetic pulse
			// keeps the orb alive without faking progress.
			const synthetic =
				state === 'thinking' || state === 'connecting'
					? 0.3 + 0.18 * Math.sin(elapsed * 2.4)
					: 0;
			const target = active
				? Math.max(
						synthetic,
						Math.min(1, Math.pow(Math.max(0, level * (speaking ? 12 : 6)), speaking ? 0.7 : 1))
					)
				: 0;
			amplitude += (target - amplitude) * (1 - Math.exp(-delta * 6));
			speech += ((active && speaking ? 1 : 0) - speech) * (1 - Math.exp(-delta * 4));
			if (active) elapsed += delta * (0.8 + amplitude * 0.3 + speech * (0.6 + amplitude * 0.4));
			const [targetLow, targetHigh] = palettes[state];
			const blend = reducedMotion.matches ? 1 : 1 - Math.exp(-delta * 5);
			shownLow = shownLow.map((value, i) => value + (targetLow[i] - value) * blend);
			shownHigh = shownHigh.map((value, i) => value + (targetHigh[i] - value) * blend);
			gl.uniform1f(timeUniform, reducedMotion.matches ? 0 : elapsed);
			gl.uniform1f(energyUniform, active ? amplitude : 0);
			gl.uniform1f(speechUniform, active ? speech : 0);
			gl.uniform3fv(colorLowUniform, shownLow);
			gl.uniform3fv(colorHighUniform, shownHigh);
			gl.uniform1f(darkUniform, canvas.closest('.dark') ? 1 : 0);
			gl.uniform1f(resolutionUniform, canvas.width);
			gl.drawArrays(gl.TRIANGLES, 0, 6);
			if (!canvas.classList.contains('rendered')) canvas.classList.add('rendered');
			if (active) frame = requestAnimationFrame(draw);
		};

		refresh = () => {
			if (!frame && !disposed) {
				lastTime = 0;
				frame = requestAnimationFrame(draw);
			}
		};
		const resize = () => {
			const size = Math.max(1, Math.round(canvas.clientWidth * 2));
			canvas.width = canvas.height = size;
			gl.viewport(0, 0, size, size);
			refresh();
		};
		const onVisibility = () => {
			cancelAnimationFrame(frame);
			frame = 0;
			if (!document.hidden) refresh();
		};
		const onContextLost = () => {
			cancelAnimationFrame(frame);
			frame = 0;
			canvas.classList.remove('rendered');
		};
		const observer = new ResizeObserver(resize);
		observer.observe(canvas);
		const themeObserver = new MutationObserver(refresh);
		themeObserver.observe(document.documentElement, {
			attributes: true,
			subtree: true,
			attributeFilter: ['class']
		});
		reducedMotion.addEventListener('change', refresh);
		document.addEventListener('visibilitychange', onVisibility);
		canvas.addEventListener('webglcontextlost', onContextLost);
		resize();

		return () => {
			disposed = true;
			cancelAnimationFrame(frame);
			observer.disconnect();
			themeObserver.disconnect();
			reducedMotion.removeEventListener('change', refresh);
			refresh = () => {};
			document.removeEventListener('visibilitychange', onVisibility);
			canvas.removeEventListener('webglcontextlost', onContextLost);
			dispose();
		};
	});
</script>

<span class="voice-orb" class:muted aria-hidden="true">
	<canvas bind:this={canvas}></canvas>
</span>

<style>
	.voice-orb {
		display: block;
		position: relative;
		width: var(--orb-size, 112px);
		aspect-ratio: 1;
		transition: opacity 240ms ease;
	}
	canvas {
		display: block;
		width: 100%;
		height: 100%;
		border-radius: 50%;
		/* Aurora fallback if WebGL is unavailable; replaced once rendered. */
		background: radial-gradient(circle at 68% 22%, #38bdf8, #14e5c5 45%, #8b5cf6 82%, #f472b6);
	}
	:global(.dark) canvas {
		background: radial-gradient(circle at 68% 22%, #7dd3fc, #2dd4bf 45%, #a78bfa 82%, #f9a8d4);
	}
	canvas:global(.rendered) {
		background: transparent;
	}
	.muted {
		opacity: 0.55;
	}
	@media (prefers-reduced-motion: reduce) {
		.voice-orb {
			transition: none;
		}
	}
</style>
