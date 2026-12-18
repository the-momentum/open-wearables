<script lang="ts">
	import ExpandChevron from '#lib/components/ui/ExpandChevron.svelte';
	import { tagClass } from '#lib/components/ui/chip.ts';
	import { MICRO, TEXT_LINK } from '#lib/components/ui/typography.ts';
	import { toggled, withAll } from '#lib/utils/collect.ts';
	import type { AppHealthTypeGroup } from '#lib/server/instance.ts';

	let { groups, chosen = $bindable([]) }: { groups: AppHealthTypeGroup[]; chosen?: string[] } =
		$props();

	let opened = $state<string[]>([]);

	const ACRONYMS: Record<string, string> = { vo2Max: 'VO2 max', bmi: 'BMI' };

	/** `heartRateVariabilitySDNN` reads as "Heart rate variability SDNN"; nutrients drop "dietary". */
	function labelOf(type: string): string {
		if (ACRONYMS[type]) return ACRONYMS[type];
		const words = type
			.replace(/^dietary(?=[A-Z])/, '')
			.replace(/([a-z0-9])([A-Z])/g, '$1 $2')
			.split(' ')
			.map((word) => (/^[A-Z0-9]+$/.test(word) ? word : word.toLowerCase()));
		const text = words.join(' ');
		return text.charAt(0).toUpperCase() + text.slice(1);
	}

	const pickedIn = (types: string[]) => types.filter((type) => chosen.includes(type)).length;
</script>

<!-- Ninety types in one wall is a list nobody reads: each group folds, and a
     closed one still says how many of it are on. -->
<div class="flex flex-col divide-y divide-border rounded-lg border border-border">
	{#each groups as group (group.name)}
		{@const picked = pickedIn(group.types)}
		{@const open = opened.includes(group.name)}

		<div class="flex flex-col">
			<div class="flex items-center gap-2 px-3 py-2">
				<button
					type="button"
					onclick={() => (opened = toggled(opened, group.name))}
					aria-expanded={open}
					class="flex flex-1 items-center gap-2 text-left"
				>
					<ExpandChevron {open} />
					<span class="flex-1 text-xs font-medium text-foreground">{group.name}</span>
					<span class={MICRO}>{picked} of {group.types.length}</span>
				</button>
				<button
					type="button"
					onclick={() => (chosen = withAll(chosen, group.types, picked < group.types.length))}
					class={TEXT_LINK}
				>
					{picked < group.types.length ? 'Select all' : 'Clear all'}
				</button>
			</div>

			{#if open}
				<div class="flex flex-wrap gap-1.5 px-3 pt-1 pb-3">
					{#each group.types as type (type)}
						<button
							type="button"
							onclick={() => (chosen = toggled(chosen, type))}
							aria-pressed={chosen.includes(type)}
							title={type}
							class={tagClass(chosen.includes(type))}
						>
							{labelOf(type)}
						</button>
					{/each}
				</div>
			{/if}
		</div>
	{/each}
</div>
