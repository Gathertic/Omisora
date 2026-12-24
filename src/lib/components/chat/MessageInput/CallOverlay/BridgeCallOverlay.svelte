<script lang="ts">
	import { getAccessToken } from '$lib/stores/session';
	import { createEventDispatcher, getContext, onMount } from 'svelte';
	import { settings, voiceCall } from '$lib/stores';
	import type { RealtimeCall } from '$lib/utils/realtime';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import VoiceOrb from './VoiceOrb.svelte';
	import VoiceAvatar from './VoiceAvatar.svelte';
	import { getChatContext } from '$lib/components/chat/context';

	const { models } = getChatContext();

	export let bridge: RealtimeCall;
	export let modelId = '';
	let failedAvatar = '';
	let avatarView: VoiceAvatar;
	$: bridge.animationPlayer = (name) =>
		showAvatar ? (avatarView?.playAnimation(name) ?? 'unavailable') : 'unavailable';
	let readyAvatar = '';
	$: avatar = ($models ?? []).find((model) => model.id === modelId)?.info?.meta?.voice_avatar;
	$: showAvatar = avatar?.file_id && failedAvatar !== avatar.file_id;

	const i18n = getContext<any>('i18n');
	const dispatch = createEventDispatcher();

	// Omisora live-call states (DESIGN-RESEARCH.md section 5/8). Every state
	// has a text label + motion + colour, never colour alone.
	type CallState =
		| 'connecting'
		| 'listening'
		| 'user-speaking'
		| 'thinking'
		| 'speaking'
		| 'interrupted'
		| 'muted'
		| 'error'
		| 'ended';
	let callState: CallState = 'connecting';
	let ended = false;
	let interrupted = false;
	let hasConnected = false;
	$: if (bridge.connected) hasConnected = true;
	$: callState = bridge.error
		? 'error'
		: ended
			? 'ended'
			: bridge.connecting || (!bridge.connected && !hasConnected)
				? 'connecting'
				: !bridge.connected
					? 'ended'
					: interrupted
						? 'interrupted'
						: bridge.approval
							? 'thinking'
							: bridge.speaking
								? 'speaking'
								: bridge.working
									? 'thinking'
									: bridge.muted
										? 'muted'
										: bridge.userSpeaking
											? 'user-speaking'
											: 'listening';
	$: unavailable = !bridge.connected;
	$: status =
		callState === 'error'
			? $i18n.t('Call disconnected')
			: callState === 'ended'
				? $i18n.t('Call ended')
				: callState === 'connecting'
					? $i18n.t('Connecting...')
					: callState === 'interrupted'
						? $i18n.t('Interrupted')
						: bridge.approval
							? $i18n.t('Waiting for approval')
							: callState === 'thinking'
								? $i18n.t('Thinking...')
								: callState === 'speaking'
									? $i18n.t('Speaking')
									: callState === 'muted'
										? $i18n.t('Microphone off')
										: callState === 'user-speaking'
											? $i18n.t('Listening to you')
											: $i18n.t('Listening');
	$: hint =
		callState === 'speaking'
			? bridge.muted
				? $i18n.t('Microphone off')
				: $i18n.t('Tap to interrupt')
			: callState === 'muted'
				? $i18n.t('Unmute to continue')
				: callState === 'listening'
					? $i18n.t('Speak now')
					: '';

	const endCall = () => {
		ended = true;
		bridge.end();
		voiceCall.set(false);
		dispatch('close');
	};

	let sectionEl: HTMLElement;

	onMount(() => {
		const handleKeydown = (event: KeyboardEvent) => {
			const target = event.target as HTMLElement;
			if (
				event.key.toLowerCase() === 'm' &&
				$settings?.keyboardShortcuts !== false &&
				!event.repeat &&
				!event.metaKey &&
				!event.ctrlKey &&
				!event.altKey &&
				!target.closest('input, textarea, select, [contenteditable="true"], [role="textbox"]') &&
				bridge.connected
			) {
				event.preventDefault();
				bridge.mute();
			}
		};
		document.addEventListener('keydown', handleKeydown);

		// Feed the smoothed audio level into CSS (--level) each frame. One
		// pulse for both ends: output level while the model speaks, mic
		// level while listening. Fast attack, slow release.
		let frame = 0;
		let shown = 0;
		let lastInterruption = bridge.animationInterruption;
		let interruptTimer: ReturnType<typeof setTimeout> | undefined;
		const tick = () => {
			frame = requestAnimationFrame(tick);
			if (document.hidden || !sectionEl) return;
			if (bridge.animationInterruption !== lastInterruption) {
				lastInterruption = bridge.animationInterruption;
				shown = Math.max(shown, 0.65);
				interrupted = true;
				clearTimeout(interruptTimer);
				interruptTimer = setTimeout(() => (interrupted = false), 900);
			}
			const raw = bridge.speaking
				? bridge.outputLevel * 6
				: bridge.muted || !bridge.connected
					? 0
					: bridge.inputLevel * 4;
			const target = Math.min(1, Math.pow(Math.max(0, raw), 0.7));
			shown += (target - shown) * (target > shown ? 0.55 : 0.12);
			if (shown < 0.004) shown = 0;
			sectionEl.style.setProperty('--level', shown.toFixed(3));
		};
		frame = requestAnimationFrame(tick);

		return () => {
			document.removeEventListener('keydown', handleKeydown);
			cancelAnimationFrame(frame);
			clearTimeout(interruptTimer);
			bridge.animationPlayer = undefined;
		};
	});
</script>

<section
	bind:this={sectionEl}
	class="bridge-call"
	class:avatar-call={showAvatar}
	data-state={callState}
	aria-label={$i18n.t('Voice call')}
>
	<div class="aurora" aria-hidden="true"></div>
	<div class="call-stage">
		<div class="orb-wrap">
			<button
				type="button"
				class="orb-button"
				class:avatar-button={showAvatar}
				disabled={!bridge.speaking}
				aria-label={$i18n.t('Stop speaking')}
				on:click={() => bridge.stopSpeaking()}
			>
				{#if showAvatar && avatar}
					{@const selectedAvatar = avatar}
					{#key selectedAvatar.file_id}
						<div
							class="avatar-content"
							class:unavailable-avatar={unavailable}
							class:loading-avatar={readyAvatar !== selectedAvatar.file_id}
						>
							<VoiceAvatar
								bind:this={avatarView}
								interruption={bridge.animationInterruption}
								config={selectedAvatar}
								speaking={bridge.playbackActive && !unavailable}
								listening={bridge.userSpeaking && !bridge.muted && !unavailable}
								level={bridge.outputLevel}
								active={!unavailable}
								on:ready={() => {
									readyAvatar = selectedAvatar.file_id;
								}}
								on:error={() => {
									failedAvatar = selectedAvatar.file_id;
								}}
							/>
						</div>
					{/key}
					{#if readyAvatar !== selectedAvatar.file_id}
						<div class="avatar-loading" role="status">
							<Spinner className="size-6 text-base-400 dark:text-base-500" />
							<span class="sr-only">{$i18n.t('Loading avatar...')}</span>
						</div>
					{/if}
				{:else}
					<VoiceOrb
						state={callState}
						speaking={bridge.speaking && !unavailable}
						level={unavailable
							? 0
							: bridge.speaking
								? bridge.outputLevel
								: bridge.muted
									? 0
									: bridge.inputLevel}
						muted={unavailable || (bridge.muted && !bridge.speaking)}
					/>
				{/if}
			</button>
		</div>

		<div class="wave-bars" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div>

		<div class="call-status" role="status" aria-live="polite" aria-atomic="true">
			<p class="status-label">
				{#if callState === 'connecting'}<span class="connecting-dots" aria-hidden="true"
						><i></i><i></i><i></i></span
					>{/if}
				{status}
			</p>
			<p class="status-hint">{hint}</p>
		</div>

		<div class="caption-strip" aria-live="off">
			{#if bridge.caption}
				<span class="caption-who"
					>{bridge.captionFromUser ? $i18n.t('You') : $i18n.t('Speaking')}</span
				>
				<span class="caption-text">{bridge.caption}</span>
			{/if}
		</div>

		{#if bridge.backgroundTasks?.length}
			<div class="bg-tasks">
				{#each bridge.backgroundTasks as task (task.id)}
					<div class="bg-task" data-status={task.status} role="status">
						{#if task.thumbnailUrl}
							<img src={task.thumbnailUrl} alt="" class="bg-thumb" />
						{:else}
							<span class="bg-dot" aria-hidden="true"></span>
						{/if}
						<span class="bg-label">{task.label}</span>
						<span class="bg-state">
							{task.status === 'working'
								? $i18n.t('Working...')
								: task.status === 'done'
									? $i18n.t('Done')
									: $i18n.t('Failed')}
						</span>
					</div>
				{/each}
			</div>
		{/if}

		{#if bridge.error}
			<div class="call-error">
				<p role="alert">{bridge.error}</p>
				<button type="button" class="text-action" on:click={() => bridge.connect(getAccessToken())}>
					{$i18n.t('Retry')}
				</button>
			</div>
		{/if}
	</div>

	<footer>
		<div class="call-controls">
			<button
				type="button"
				class="call-control mute-control"
				class:is-muted={bridge.muted}
				aria-label={bridge.muted ? $i18n.t('Unmute') : $i18n.t('Mute')}
				aria-pressed={bridge.muted}
				title={`${bridge.muted ? $i18n.t('Unmute') : $i18n.t('Mute')} (M)`}
				disabled={unavailable}
				on:click={() => bridge.mute()}
			>
				<svg
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="1.5"
					aria-hidden="true"
				>
					<path
						stroke-linecap="round"
						stroke-linejoin="round"
						d="M12 15.75a3 3 0 0 0 3-3V4.5a3 3 0 0 0-6 0v8.25a3 3 0 0 0 3 3Zm-6-4.5v1.5a6 6 0 0 0 12 0v-1.5M12 18.75v3M9 21.75h6"
					/>
					{#if bridge.muted}<path stroke-linecap="round" d="m3 3 18 18" />{/if}
				</svg>
				<span>{bridge.muted ? $i18n.t('Unmute') : $i18n.t('Mute')}</span>
			</button>
			<button type="button" class="call-control end-control" on:click={endCall}>
				<svg
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="1.5"
					aria-hidden="true"
				>
					<path
						stroke-linecap="round"
						stroke-linejoin="round"
						d="M3.3 15.4c-.8.3-1.7-.3-1.7-1.2v-2.1c0-.8.3-1.5 1-1.9 5.5-3.5 13.3-3.5 18.8 0 .7.4 1 1.1 1 1.9v2.1c0 .9-.9 1.5-1.7 1.2l-4-1.4a1.3 1.3 0 0 1-.9-1.2v-1.3a15 15 0 0 0-7.6 0v1.3c0 .5-.4 1-.9 1.2Z"
					/>
				</svg>
				<span>{$i18n.t('End call')}</span>
			</button>
		</div>
	</footer>
</section>

<style>
	/* Omisora aurora live call. JS sets --level (0..1) per frame; state
	   palettes come from data-state (DESIGN-RESEARCH.md section 8.1). */
	.bridge-call {
		--level: 0;
		--c1: #14e5c5;
		--c2: #38bdf8;
		--c3: #2dd4bf;
		--c4: #38bdf8;
		--glow-opacity: 0.38;
		--flow-duration: 7s;
		--orb-size: min(38vmin, 220px);
		position: relative;
		isolation: isolate;
		overflow: hidden;
		display: flex;
		flex-direction: column;
		width: 100%;
		min-height: 100%;
		padding: 0 16px max(24px, env(safe-area-inset-bottom));
		color: var(--color-base-900);
		animation: call-in 280ms cubic-bezier(0.22, 1, 0.36, 1);
	}
	:global(.dark) .bridge-call {
		color: var(--color-base-100);
		--glow-opacity: 0.55;
	}
	.bridge-call[data-state='connecting'] {
		--c1: #64748b;
		--c2: #94a3b8;
		--c3: #64748b;
		--c4: #cbd5e1;
		--glow-opacity: 0.28;
		--flow-duration: 6s;
	}
	.bridge-call[data-state='user-speaking'] {
		--c3: #818cf8;
		--c4: #14e5c5;
		--flow-duration: 3.5s;
	}
	.bridge-call[data-state='thinking'] {
		--c1: #8b5cf6;
		--c2: #fbbf24;
		--c3: #6366f1;
		--c4: #8b5cf6;
		--flow-duration: 4.5s;
	}
	.bridge-call[data-state='speaking'] {
		--c1: #38bdf8;
		--c2: #8b5cf6;
		--c3: #f472b6;
		--c4: #38bdf8;
		--flow-duration: 3s;
	}
	.bridge-call[data-state='interrupted'] {
		--c1: #ffffff;
		--c2: #14e5c5;
		--c3: #38bdf8;
		--c4: #ffffff;
		--glow-opacity: 0.75;
		--flow-duration: 1.2s;
	}
	.bridge-call[data-state='muted'],
	.bridge-call[data-state='ended'] {
		--c1: #94a3b8;
		--c2: #cbd5e1;
		--c3: #94a3b8;
		--c4: #e2e8f0;
		--glow-opacity: 0.18;
	}
	.bridge-call[data-state='error'] {
		--c1: #f87171;
		--c2: #fb923c;
		--c3: #f87171;
		--c4: #fca5a5;
		--glow-opacity: 0.32;
	}

	/* Ambient aurora wash behind the whole stage. */
	.aurora {
		position: absolute;
		inset: -30% -20%;
		z-index: -2;
		background:
			radial-gradient(45% 40% at 30% 35%, var(--c1), transparent 70%),
			radial-gradient(45% 40% at 72% 30%, var(--c2), transparent 70%),
			radial-gradient(50% 45% at 55% 78%, var(--c3), transparent 70%),
			radial-gradient(40% 38% at 22% 82%, var(--c4), transparent 70%);
		filter: blur(60px) saturate(calc(1 + var(--level) * 0.7));
		opacity: calc(var(--glow-opacity) * (0.55 + var(--level) * 0.8));
		transform: scale(calc(1 + var(--level) * 0.06));
		animation: aurora-drift var(--flow-duration) ease-in-out infinite alternate;
		transition: opacity 400ms ease;
		pointer-events: none;
	}
	@keyframes aurora-drift {
		from {
			transform: translate(-2%, -1%) scale(calc(1 + var(--level) * 0.06));
		}
		to {
			transform: translate(2%, 2%) scale(calc(1.05 + var(--level) * 0.06));
		}
	}
	@keyframes call-in {
		from {
			opacity: 0;
			transform: translateY(10px) scale(0.99);
		}
	}

	.call-stage {
		flex: 1;
		display: flex;
		flex-direction: column;
		align-items: center;
		justify-content: center;
		min-height: 260px;
		padding: 32px 8px 16px;
		gap: 4px;
	}

	/* Flowing RGB halo around the orb core. */
	.orb-wrap {
		position: relative;
		flex-shrink: 0;
	}
	.orb-wrap::before,
	.orb-wrap::after {
		content: '';
		position: absolute;
		inset: -16%;
		border-radius: 50%;
		background: conic-gradient(var(--c1), var(--c2), var(--c3), var(--c4), var(--c1));
		filter: blur(calc(22px + var(--level) * 30px)) saturate(calc(1 + var(--level) * 0.8));
		opacity: calc(var(--glow-opacity) * (0.6 + var(--level) * 0.75));
		animation:
			halo-spin var(--flow-duration) linear infinite,
			halo-breathe 3.2s ease-in-out infinite;
		z-index: -1;
		pointer-events: none;
	}
	.orb-wrap::after {
		inset: -4%;
		filter: blur(calc(12px + var(--level) * 16px));
		animation-direction: reverse, normal;
		opacity: calc(var(--glow-opacity) * 0.85);
	}
	@keyframes halo-spin {
		to {
			transform: rotate(360deg) scale(calc(0.94 + var(--level) * 0.22));
		}
		from {
			transform: rotate(0deg) scale(calc(0.94 + var(--level) * 0.22));
		}
	}
	@keyframes halo-breathe {
		50% {
			scale: 1.05;
		}
	}
	.bridge-call[data-state='muted'] .orb-wrap::before,
	.bridge-call[data-state='muted'] .orb-wrap::after,
	.bridge-call[data-state='error'] .orb-wrap::before,
	.bridge-call[data-state='error'] .orb-wrap::after,
	.bridge-call[data-state='ended'] .orb-wrap::before,
	.bridge-call[data-state='ended'] .orb-wrap::after,
	.bridge-call[data-state='muted'] .aurora,
	.bridge-call[data-state='error'] .aurora,
	.bridge-call[data-state='ended'] .aurora {
		animation: none;
	}

	.orb-button {
		display: block;
		padding: 6px;
		border-radius: 50%;
	}
	.orb-button:disabled {
		cursor: default;
	}

	.wave-bars {
		display: flex;
		gap: 3px;
		align-items: center;
		height: 20px;
		margin-top: 14px;
		color: var(--c2);
	}
	.wave-bars i {
		width: 3px;
		border-radius: 2px;
		background: currentColor;
		opacity: 0.9;
		height: calc(4px + var(--level) * 16px * var(--k, 1));
		transition: height 70ms linear;
	}
	.wave-bars i:nth-child(1) {
		--k: 0.45;
	}
	.wave-bars i:nth-child(2) {
		--k: 0.8;
	}
	.wave-bars i:nth-child(3) {
		--k: 1;
	}
	.wave-bars i:nth-child(4) {
		--k: 0.8;
	}
	.wave-bars i:nth-child(5) {
		--k: 0.45;
	}

	.call-status {
		margin-top: 6px;
		text-align: center;
	}
	.status-label {
		display: flex;
		align-items: center;
		justify-content: center;
		gap: 8px;
		font-size: 17px;
		line-height: 24px;
		font-weight: 550;
		letter-spacing: 0.01em;
	}
	.status-hint {
		min-height: 18px;
		margin-top: 4px;
		color: var(--color-base-600);
		font-size: 12.5px;
		line-height: 18px;
	}
	:global(.dark) .status-hint {
		color: var(--color-base-400);
	}
	.connecting-dots {
		display: inline-flex;
		gap: 3px;
	}
	.connecting-dots i {
		width: 5px;
		height: 5px;
		border-radius: 50%;
		background: currentColor;
		animation: pulse 1.2s ease-in-out infinite;
	}
	.connecting-dots i:nth-child(2) {
		animation-delay: 0.18s;
	}
	.connecting-dots i:nth-child(3) {
		animation-delay: 0.36s;
	}
	@keyframes pulse {
		50% {
			opacity: 0.25;
			transform: scale(0.8);
		}
	}

	.caption-strip {
		min-height: 46px;
		max-width: min(42ch, 92vw);
		margin-top: 10px;
		padding: 7px 14px;
		border-radius: 16px;
		font-size: 15px;
		line-height: 1.45;
		text-align: center;
		display: -webkit-box;
		-webkit-line-clamp: 2;
		line-clamp: 2;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}
	.caption-strip:not(:empty) {
		background: rgba(255, 255, 255, 0.82);
		box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.06);
	}
	:global(.dark) .caption-strip:not(:empty) {
		background: rgba(0, 0, 0, 0.55);
		color: #fff;
		box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.08);
	}
	.caption-who {
		font-size: 11px;
		font-weight: 600;
		text-transform: uppercase;
		letter-spacing: 0.06em;
		opacity: 0.65;
		margin-inline-end: 8px;
	}

	.bg-tasks {
		display: flex;
		flex-direction: column;
		gap: 6px;
		margin-top: 10px;
		max-width: min(420px, 92vw);
		width: 100%;
	}
	.bg-task {
		display: flex;
		align-items: center;
		gap: 10px;
		padding: 8px 12px;
		border-radius: 16px;
		background: rgba(255, 255, 255, 0.78);
		box-shadow:
			0 4px 18px rgba(0, 0, 0, 0.07),
			inset 0 0 0 1px rgba(0, 0, 0, 0.06);
		backdrop-filter: blur(12px);
		font-size: 13px;
	}
	:global(.dark) .bg-task {
		background: rgba(24, 24, 27, 0.72);
		box-shadow:
			0 4px 18px rgba(0, 0, 0, 0.4),
			inset 0 0 0 1px rgba(255, 255, 255, 0.08);
	}
	.bg-thumb {
		width: 40px;
		height: 40px;
		border-radius: 10px;
		object-fit: cover;
		flex-shrink: 0;
	}
	.bg-dot {
		width: 10px;
		height: 10px;
		margin: 0 5px;
		border-radius: 50%;
		flex-shrink: 0;
		background: conic-gradient(var(--c1), var(--c2), var(--c3), var(--c4), var(--c1));
		animation: halo-spin 2.4s linear infinite;
	}
	.bg-task[data-status='done'] .bg-dot {
		background: #22c55e;
		animation: none;
	}
	.bg-task[data-status='failed'] .bg-dot {
		background: #ef4444;
		animation: none;
	}
	.bg-label {
		flex: 1;
		min-width: 0;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.bg-state {
		flex-shrink: 0;
		font-size: 12px;
		font-weight: 550;
		opacity: 0.75;
	}

	.call-error {
		max-width: 300px;
		margin-top: 12px;
		text-align: center;
		font-size: 13px;
		line-height: 19px;
	}
	.call-error .text-action {
		margin-top: 8px;
	}
	footer {
		flex-shrink: 0;
		padding-top: 12px;
	}
	.text-action {
		min-height: 44px;
		text-align: start;
		font-size: 13px;
		font-weight: 550;
		text-underline-offset: 3px;
	}
	.text-action:hover {
		text-decoration: underline;
	}
	.call-controls {
		display: flex;
		align-items: center;
		justify-content: center;
		flex-wrap: wrap;
		gap: 12px;
	}
	.call-control {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		gap: 8px;
		min-width: 116px;
		min-height: 48px;
		padding: 11px 20px;
		border-radius: 999px;
		font-size: 13px;
		line-height: 20px;
		font-weight: 550;
		backdrop-filter: blur(12px);
		transition:
			background 160ms ease,
			color 160ms ease,
			transform 160ms ease;
	}
	.call-control:active {
		transform: scale(0.97);
	}
	.call-control svg {
		width: 19px;
		height: 19px;
		flex-shrink: 0;
	}
	.mute-control {
		background: rgba(255, 255, 255, 0.75);
		box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.08);
	}
	.mute-control:hover {
		background: rgba(255, 255, 255, 0.95);
	}
	:global(.dark) .mute-control {
		background: rgba(255, 255, 255, 0.09);
		box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.1);
	}
	:global(.dark) .mute-control:hover {
		background: rgba(255, 255, 255, 0.16);
	}
	.mute-control.is-muted {
		background: var(--color-base-900);
		color: white;
	}
	:global(.dark) .mute-control.is-muted {
		background: var(--color-base-100);
		color: var(--color-base-900);
	}
	.end-control {
		background: #fff0ef;
		color: #b42324;
		box-shadow: inset 0 0 0 1px rgba(180, 35, 36, 0.16);
	}
	.end-control:hover {
		background: #ffe1df;
	}
	:global(.dark) .end-control {
		background: #392526;
		color: #f2a3a3;
	}
	:global(.dark) .end-control:hover {
		background: #482a2c;
	}
	button:focus-visible {
		outline: 2px solid var(--c2);
		outline-offset: 4px;
	}
	.call-control:disabled,
	.text-action:disabled {
		opacity: 0.45;
		cursor: default;
	}

	.avatar-call {
		height: 100%;
		padding-inline: 0;
	}
	.avatar-call .call-stage {
		min-height: 0;
		padding: 0;
	}
	.avatar-call .orb-wrap {
		flex: 1;
		width: 100%;
		display: flex;
	}
	.avatar-call .orb-wrap::before,
	.avatar-call .orb-wrap::after {
		inset: 6% 12%;
	}
	.avatar-call footer {
		padding-inline: 16px;
	}
	.avatar-button {
		flex: 1;
		width: 100%;
		min-height: 160px;
		position: relative;
		padding: 0;
		border-radius: 16px;
		overflow: hidden;
	}
	.avatar-content {
		position: absolute;
		inset: 0;
		width: 100%;
		height: 100%;
		transition: opacity 240ms ease;
	}
	.unavailable-avatar {
		opacity: 0.35;
	}
	.loading-avatar {
		opacity: 0;
	}
	.avatar-loading {
		position: absolute;
		inset: 0;
		display: grid;
		place-items: center;
	}

	@media (max-width: 640px) {
		.bridge-call {
			--orb-size: min(52vw, 200px);
			padding-inline: 10px;
		}
		.call-control {
			min-width: 0;
			flex: 1;
			max-width: 180px;
		}
		.status-label {
			font-size: 16px;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.bridge-call,
		.aurora,
		.orb-wrap::before,
		.orb-wrap::after,
		.connecting-dots i,
		.bg-dot {
			animation: none;
		}
		.aurora {
			transform: none;
			opacity: calc(var(--glow-opacity) * 0.8);
		}
		.wave-bars i {
			transition: none;
			height: 8px;
		}
		.call-control,
		.avatar-content {
			transition: none;
		}
	}
	@media (forced-colors: active) {
		.aurora,
		.orb-wrap::before,
		.orb-wrap::after {
			display: none;
		}
		.bridge-call {
			border: 1px solid CanvasText;
		}
	}
</style>
