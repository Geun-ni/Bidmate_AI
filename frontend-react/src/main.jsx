import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout.jsx";
import { AppStateProvider } from "./state/AppState.jsx";
import Dashboard from "./pages/Dashboard.jsx";
import CompanyForm from "./pages/CompanyForm.jsx";
import NoticeDetail from "./pages/NoticeDetail.jsx";
import Login from "./pages/Login.jsx";
import PasswordReset from "./pages/PasswordReset.jsx";
import Survey from "./pages/Survey.jsx";
import Connect from "./pages/Connect.jsx";
import { PrivacyPolicy, Terms } from "./pages/Policy.jsx";
import AdminCompanies from "./pages/AdminCompanies.jsx";
import AdminFeedback from "./pages/AdminFeedback.jsx";
import AdminReview from "./pages/AdminReview.jsx";
import AdminLlm from "./pages/AdminLlm.jsx";
import NotFound from "./pages/NotFound.jsx";
import "./styles/global.css";

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <BrowserRouter>
      <AppStateProvider>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<Dashboard />} />
            <Route path="company" element={<CompanyForm />} />
            <Route path="login" element={<Login />} />
            <Route path="password-reset" element={<PasswordReset />} />
            <Route path="feedback" element={<Survey />} />
            <Route path="connect" element={<Connect />} />
            <Route path="privacy" element={<PrivacyPolicy />} />
            <Route path="terms" element={<Terms />} />
            <Route path="admin/companies" element={<AdminCompanies key="view" mode="view" />} />
            <Route path="admin/companies/edit" element={<AdminCompanies key="edit" mode="edit" />} />
            <Route path="admin/feedback" element={<AdminFeedback />} />
            <Route path="admin/reviews" element={<AdminReview />} />
            <Route path="admin/llm" element={<AdminLlm />} />
            <Route path="notices/:id" element={<NoticeDetail />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </AppStateProvider>
    </BrowserRouter>
  </StrictMode>,
);
