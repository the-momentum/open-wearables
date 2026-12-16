<script lang="ts">
	import { cn } from '#lib/utils/cn.ts';
	import CopyButton from './CopyButton.svelte';

	let { label, value, mono = false }: { label: string; value: string; mono?: boolean } = $props();

	const fieldId = $props.id();
</script>

<div class="flex flex-col gap-2">
	<label for={fieldId} class="text-sm font-medium">{label}</label>
	<div class="flex items-center gap-3">
		<!-- Borderless, so it reads as something to copy, not to edit. -->
		<input
			id={fieldId}
			readonly
			{value}
			class={cn(
				'min-h-11 min-w-0 flex-1 rounded-lg bg-surface-muted px-4 text-sm',
				mono && 'text-center font-mono tracking-[0.2em]'
			)}
		/>
		<CopyButton {value} {label} place="field" />
	</div>
</div>
