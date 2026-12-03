export const asArray = <T,>(value: T[] | null | undefined): T[] => value ?? [];

export const asString = (value: string | null | undefined, fallback = ''): string => value ?? fallback;

export const formatErrorMessage = (err: unknown): string => (err instanceof Error ? err.message : String(err));
