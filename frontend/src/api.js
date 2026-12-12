import axios from 'axios';

const rawApiBase = (import.meta.env.VITE_API_BASE_URL || '/api').trim();
const API_BASE = rawApiBase.replace(/\/+$/, '') || '/api';

const api = axios.create({
  baseURL: API_BASE,
  headers: {
    'Content-Type': 'application/json',
  },
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token');
  if (token && token !== 'undefined' && token !== 'null') {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const isAuthError =
      error.response &&
      (error.response.status === 401 ||
        (error.response.status === 403 &&
          (error.response.data?.code === 'token_not_valid' ||
            error.response.data?.detail === 'Authentication credentials were not provided.')));

    if (isAuthError) {
      localStorage.removeItem('access_token');
      localStorage.removeItem('refresh_token');
      localStorage.removeItem('user_id');
      localStorage.removeItem('username');
      localStorage.removeItem('email');
      if (
        typeof window !== 'undefined' &&
        window.location.pathname !== '/login' &&
        window.location.pathname !== '/register'
      ) {
        window.location.href = '/login';
      }
    }
    return Promise.reject(error);
  }
);

export default api;

export const authAPI = {
  login: (username, password) =>
    axios.post(`${API_BASE}/auth/login/`, { username, password }),
  token: (username, password) =>
    axios.post(`${API_BASE}/auth/token/`, { username, password }),
  refresh: (refresh) =>
    axios.post(`${API_BASE}/auth/token/refresh/`, { refresh }),
  register: (userData) =>
    axios.post(`${API_BASE}/auth/register/`, userData),
  verify: (token) => axios.post(`${API_BASE}/auth/token/verify/`, { token }),
  logout: (refresh) =>
    axios.post(`${API_BASE}/auth/logout/`, { refresh }),
  getProfile: () => api.get('/auth/profile/'),
  updateProfile: (data) => api.patch('/auth/profile/', data),
};

export const companiesAPI = {
  list: () => api.get('/companies/'),
  get: (id) => api.get(`/companies/${id}/`),
  enrich: (data) => api.post('/companies/enrich/', data),
  getJob: (jobId) => api.get(`/companies/jobs/${jobId}/`),
  refreshLogo: (companyId) => api.post(`/companies/${companyId}/refresh-logo/`),
};
