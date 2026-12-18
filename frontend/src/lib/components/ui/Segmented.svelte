<script lang="ts">
	import { SEGMENTS, segmentClass } from './chip';

	type Segment = { value: string; label: string; href?: string };

	let {
		label,
		items,
		selected,
		onselect,
		size = 'md'
	}: {
		/** Names the group for assistive tech; the visible caption is the caller's. */
		label: string;
		items: Segment[];
		selected: string;
		onselect?: (value: string) => void;
		size?: 'sm' | 'md';
	} = $props();
</script>

<!-- Hrefs come from the caller, which resolves them. -->
<!-- eslint-disable svelte/no-navigation-without-resolve -->
<div class="{SEGMENTS} p-0.5" role="group" aria-label={label}>
	{#each items as item (item.value)}
		{@const active = item.value === selected}
		{#if item.href}
			<!-- A plain click on the chosen segment goes nowhere: its href can differ
			     from the URL (an implicit default) and would reload what is on screen. -->
			<a
				href={item.href}
				aria-current={active ? 'true' : undefined}
				data-sveltekit-reset="false"
				onclick={(event) => {
					const plain = !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey);
					if (active && plain && event.button === 0) event.preventDefault();
				}}
				class={segmentClass(active, size)}
			>
				{item.label}
			</a>
		{:else}
			<button
				type="button"
				onclick={() => onselect?.(item.value)}
				aria-pressed={active}
				class={segmentClass(active, size)}
			>
				{item.label}
			</button>
		{/if}
	{/each}
</div>
