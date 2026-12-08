/**
 * A tinted background with the foreground that belongs to it. Written out three
 * times before this existed - badges, status pills and tile icons - with the
 * same colour under two names.
 */
export type Tone = 'primary' | 'success' | 'warning' | 'danger' | 'neutral' | 'muted';

/** The colour on a 10% tint of itself, AA as small text. */
export const TONE: Record<Tone, string> = {
	primary: 'bg-primary/10 text-primary',
	success: 'bg-success/10 text-success',
	warning: 'bg-warning/10 text-warning',
	danger: 'bg-danger/10 text-danger',
	neutral: 'bg-surface-muted text-muted-foreground',
	muted: 'bg-surface-muted text-secondary-foreground'
};

/** The same tones as a raw colour, for a stroke or a figure that is not a pill. */
export const TONE_COLOUR: Record<Tone, string> = {
	primary: 'var(--color-primary)',
	success: 'var(--color-success)',
	warning: 'var(--color-warning)',
	danger: 'var(--color-danger)',
	neutral: 'var(--color-muted-foreground)',
	muted: 'var(--color-muted-foreground)'
};

/** A status as a meter's fill: paler than the ink, so a long bar does not shout. */
export const TONE_FILL: Record<Exclude<Tone, 'neutral' | 'muted'>, string> = {
	primary: 'bg-primary-soft',
	success: 'bg-success-soft',
	warning: 'bg-warning-soft',
	danger: 'bg-danger-soft'
};
