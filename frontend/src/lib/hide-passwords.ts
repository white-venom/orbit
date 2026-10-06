// Hides every password or secret field that was shown with its eye button (components/ui/password-input.tsx).
// A form's own submit (Enter, or a submit button inside it) already hides its fields; dialogs whose Save button sits in
// the footer, outside the <form>, call this when they save.
export const HIDE_PASSWORDS_EVENT = 'orbit:hide-passwords'

export function hidePasswords(): void {
  if (typeof document !== 'undefined') document.dispatchEvent(new Event(HIDE_PASSWORDS_EVENT))
}
