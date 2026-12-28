export function mountDatePicker(root: HTMLElement, options: { lang: () => string; invalid: string }): void;
export function parseDate(text: string): Date | null;
export function typeDate(text: string, deleting?: boolean): string;
export function typeTime(text: string, deleting?: boolean): string;
export function typeInto(input: HTMLInputElement, typer: (text: string, deleting: boolean) => string): void;
