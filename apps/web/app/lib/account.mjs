// ONE-175: the password form. Passwords are taken as typed (never trimmed); the API enforces the same rules.
export const PASSWORD_MIN = 12;
export const PASSWORD_MAX = 1024;

function raw(form, name) {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
}

// { current_password, new_password } when the form is usable, otherwise null.
export function passwordChange(form) {
  const current = raw(form, "current_password");
  const next = raw(form, "new_password");
  const again = raw(form, "new_password_again");
  if (!current || current.length > PASSWORD_MAX) return null;
  if (next.length < PASSWORD_MIN || next.length > PASSWORD_MAX || next !== again || next === current) return null;
  return { current_password: current, new_password: next };
}
