// Treat the bearer as data, never as Nginx configuration text.
function authorization() {
    return "Bearer " + process.env.FORMULA_MCP_TOKEN;
}

export default { authorization };
