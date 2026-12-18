<script lang="ts">
	import type { ProviderBrand } from '#lib/providers/labels.ts';
	import ProviderLogo from '#lib/components/providers/ProviderLogo.svelte';
	import NumberField from '#lib/components/ui/NumberField.svelte';
	import { chipClass } from '#lib/components/ui/chip.ts';
	import { MICRO } from '#lib/components/ui/typography.ts';
	import { MAX_CONNECTIONS } from '#lib/seed/catalogue.ts';
	import { LIMITS } from '#lib/seed/draft.ts';
	import { cn } from '#lib/utils/cn.ts';
	import { toggled } from '#lib/utils/collect.ts';

	let {
		providers,
		chosen = $bindable([]),
		connections = $bindable(2)
	}: {
		providers: ProviderBrand[];
		chosen?: string[];
		connections?: number;
	} = $props();

	const full = $derived(chosen.length >= MAX_CONNECTIONS);
</script>

<div class="flex flex-col gap-3">
	<div class="flex flex-col gap-1.5">
		<span class={MICRO}>Providers</span>
		<div class="flex flex-wrap gap-1.5">
			<button
				type="button"
				aria-pressed={chosen.length === 0}
				onclick={() => (chosen = [])}
				class={chipClass(chosen.length === 0)}
			>
				Any
			</button>
			{#each providers as provider (provider.provider)}
				{@const on = chosen.includes(provider.provider)}
				<button
					type="button"
					aria-pressed={on}
					disabled={!on && full}
					onclick={() => (chosen = toggled(chosen, provider.provider))}
					class={cn(chipClass(on), 'normal-case')}
				>
					<ProviderLogo {provider} size="xs" />
					{provider.name}
				</button>
			{/each}
		</div>
	</div>

	<!-- A picked list sets the count itself: the backend keeps the first
	     `num_connections`, so a separate number could only drop some. -->
	{#if chosen.length === 0}
		<NumberField
			label="Connections per user"
			wide
			bind:value={connections}
			min={LIMITS.connections[0]}
			max={LIMITS.connections[1]}
			unit="at random"
		/>
	{:else}
		<p class={MICRO}>
			Each user connects to all {chosen.length}.{#if full}
				That is the most a user can have.{/if}
		</p>
	{/if}
</div>
