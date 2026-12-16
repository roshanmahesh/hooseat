export function isVirginiaEmail(email: string): boolean {
  // Same rule as the backend: exactly @virginia.edu, no subdomains or lookalikes.
  return /^[^\s@]+@virginia\.edu$/i.test(email.trim());
}
