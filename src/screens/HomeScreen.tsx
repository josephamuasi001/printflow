import type { Employee } from "../api/auth";

interface Props {
  employee: Employee;
  onChangePassword: () => void;
  onSignOut: () => void;
}

/**
 * Temporary signed-in screen. The dashboard with role-based navigation
 * replaces it in Milestone 4.
 */
export function HomeScreen({ employee, onChangePassword, onSignOut }: Props) {
  return (
    <section className="auth-card" aria-labelledby="home-title">
      <h2 id="home-title">Welcome, {employee.full_name}</h2>
      <p className="auth-card__intro">
        Signed in as <strong>{employee.username}</strong> ({employee.role_label}). The dashboard is being built.
      </p>
      <div className="button-row">
        <button type="button" className="button" onClick={onChangePassword}>
          Change password
        </button>
        <button type="button" className="button button--secondary" onClick={onSignOut}>
          Sign out
        </button>
      </div>
    </section>
  );
}
