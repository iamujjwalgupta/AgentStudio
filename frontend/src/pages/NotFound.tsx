import { Link } from "react-router-dom";

export function NotFound() {
  return (
    <div className="page">
      <div className="empty">
        <h3>Page not found</h3>
        <p>This page doesn&rsquo;t exist in the new app yet.</p>
        <Link className="btn btn-primary" to="/">Go to system status</Link>
      </div>
    </div>
  );
}
