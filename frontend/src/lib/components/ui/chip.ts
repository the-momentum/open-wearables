import { cn } from '#lib/utils/cn.ts';

/** On and off for anything the reader picks: filter chips, event chips. */
export const CHIP_ON = 'border-primary/40 bg-primary/10 text-primary';
export const CHIP_OFF =
	'border-border text-muted-foreground hover:bg-surface-muted hover:text-foreground';

const CHIP = 'items-center border transition-colors disabled:opacity-50';

/**
 * For a short row of filters. Shared by FilterChip (a link) and ToggleChip
 * (a button) so the two cannot drift apart.
 */
export function chipClass(selected: boolean): string {
	return cn(
		CHIP,
		'inline-flex min-h-9 gap-2 rounded-lg px-2 text-sm capitalize',
		selected ? CHIP_ON : CHIP_OFF
	);
}

const TAG = {
	xs: 'min-h-6.5 rounded-md px-2 py-0.5',
	sm: 'min-h-7 rounded-chip px-2.5 py-1'
} as const;

/**
 * For picking many from a long list - event types, workout types, series. `sm`
 * is the design's small selector chip; `xs` the tighter box an event name takes.
 */
export const tagClass = (selected: boolean, size: keyof typeof TAG = 'xs'): string =>
	cn(CHIP, 'inline-flex gap-1.5 text-left text-xs', TAG[size], selected ? CHIP_ON : CHIP_OFF);

/** The bed a segmented choice sits in; its padding and gap are the caller's. */
export const SEGMENTS = 'inline-flex items-center rounded-lg border border-border bg-surface';

/** One option of a segmented choice, the chosen one lifted; `sm` for one inside a form section. */
export const segmentClass = (active: boolean, size: 'sm' | 'md' = 'md'): string =>
	cn(
		'inline-flex items-center gap-1.5 rounded-md px-2.5 text-xs font-medium whitespace-nowrap transition-colors',
		size === 'sm' ? 'h-6.5' : 'h-7.5',
		active ? 'bg-surface-hover text-foreground' : 'text-muted-foreground hover:text-foreground'
	);
