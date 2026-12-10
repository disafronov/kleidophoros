function auth_error(r) {
  delete r.headersOut['WWW-Authenticate'];
  delete r.headersOut['Proxy-Authenticate'];
  r.headersOut['Content-Type'] = 'application/json';
  r.return(502, '{"error":"MCP upstream authentication or authorization failed; proxy administrator intervention required"}\n');
}

export default { auth_error };
