import { Route, Routes, Link } from "react-router-dom";
import { lazy, Suspense } from "react";

const ParentLogin = lazy(() => import("./components/Auth/ParentLogin"));
const ParentSignup = lazy(() => import("./components/Auth/ParentSignup"));
const ParentDashboard = lazy(() => import("./components/Dashboard/ParentDashboard"));
const AdminDashboard = lazy(() => import("./components/Admin/AdminDashboard"));
const KidChat = lazy(() => import("./components/Chat/ChatContainer"));
const NotFound = lazy(() => import("./components/Shared/NotFound"));

export default function App() {
  return (
    <Suspense fallback={<div className="loading">Loading…</div>}>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/parent/login" element={<ParentLogin />} />
        <Route path="/parent/signup" element={<ParentSignup />} />
        <Route path="/parent/dashboard/*" element={<ParentDashboard />} />
        <Route path="/admin" element={<AdminDashboard />} />
        <Route path="/kid/:linkNonce" element={<KidChat />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </Suspense>
  );
}

function Landing() {
  return (
    <main className="landing">
      <h1>Kid Learning Coach</h1>
      <p>A safe, private learning buddy for kids — supervised by parents.</p>
      <nav>
        <Link to="/parent/signup" data-testid="get-started" className="cta-primary">
          Get started
        </Link>
        <span> · </span>
        <Link to="/parent/login" data-testid="landing-parent-login">
          Parent login
        </Link>
        <span> · </span>
        <Link to="/parent/signup" data-testid="landing-parent-signup">
          Parent signup
        </Link>
      </nav>
    </main>
  );
}
