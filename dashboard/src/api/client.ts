import axios from "axios";

const TOKEN_KEY = "kuyasa_api_token";

export const api = axios.create({
  baseURL: "/api/v1",
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

export function setApiToken(token: string) {
  localStorage.setItem(TOKEN_KEY, token);
}

export function getApiToken() {
  return localStorage.getItem(TOKEN_KEY);
}