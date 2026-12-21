<script lang="ts">
	import { cn } from '#lib/utils/cn.ts';
	import Switch from './Switch.svelte';

	let {
		label,
		checked = $bindable(false),
		standalone = false
	}: {
		label: string;
		checked?: boolean;
		/** On a line of its own rather than in a row of fields: no taller than the switch from md up. */
		standalone?: boolean;
	} = $props();
</script>

<!-- One string for the words beside it and the switch's own name, so the two
     cannot say different things. As tall as a field, so it centres on a row of them. -->
<label
	class={cn(
		'flex min-h-11 items-center gap-2.5 text-sm text-foreground',
		standalone ? 'md:min-h-0' : 'md:min-h-10'
	)}
>
	<Switch bind:checked {label} />
	{label}
</label>
