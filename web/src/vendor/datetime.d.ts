export const WEEK_START: number;
export function formatLocale(lang?: string): string;
export function formatDate(value: string | number | Date, lang?: string): string;
export function formatDateLong(value: string | number | Date, lang?: string): string;
export function formatTime(value: string | number | Date, lang?: string): string;
export function formatDateTime(value: string | number | Date, lang?: string): string;
export function formatWith(value: string | number | Date, lang: string, options: Intl.DateTimeFormatOptions): string;
export function weekdayIndex(value: string | number | Date): number;
