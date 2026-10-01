import logging
import os
import re
from typing import Annotated

import pymssql
from mcp.server import MCPServer
from pydantic import Field

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("mssql_mcp_server")

def validate_table_name(table_name: str) -> str:
    """Validate and escape table name to prevent SQL injection."""
    # Allow only alphanumeric, underscore, and dot (for schema.table)
    if not re.match(r'^[a-zA-Z0-9_]+(\.[a-zA-Z0-9_]+)?$', table_name):
        raise ValueError(f"Invalid table name: {table_name}")

    # Split schema and table if present
    parts = table_name.split('.')
    if len(parts) == 2:
        # Escape both schema and table name
        return f"[{parts[0]}].[{parts[1]}]"
    else:
        # Just table name
        return f"[{table_name}]"

def get_db_config():
    """Get database configuration from environment variables."""
    # Basic configuration
    server = os.getenv("MSSQL_SERVER", "localhost")
    logger.info(f"MSSQL_SERVER environment variable: {os.getenv('MSSQL_SERVER', 'NOT SET')}")
    logger.info(f"Using server: {server}")

    # Handle LocalDB connections (Issue #6)
    # LocalDB format: (localdb)\instancename
    if server.startswith("(localdb)\\"):
        # For LocalDB, pymssql needs special formatting
        # Convert (localdb)\MSSQLLocalDB to localhost\MSSQLLocalDB with dynamic port
        instance_name = server.replace("(localdb)\\", "")
        server = f".\\{instance_name}"
        logger.info(f"Detected LocalDB connection, converted to: {server}")

    config = {
        "server": server,
        "user": os.getenv("MSSQL_USER"),
        "password": os.getenv("MSSQL_PASSWORD"),
        "database": os.getenv("MSSQL_DATABASE"),
        "port": os.getenv("MSSQL_PORT", "1433"),  # Default MSSQL port
    }
    # Port support (Issue #8)
    port = os.getenv("MSSQL_PORT")
    if port:
        try:
            config["port"] = int(port)
        except ValueError:
            logger.warning(f"Invalid MSSQL_PORT value: {port}. Using default port.")

    # Encryption settings for Azure SQL (Issue #11)
    # Check if we're connecting to Azure SQL
    if config["server"] and ".database.windows.net" in config["server"]:
        config["tds_version"] = "7.4"  # Required for Azure SQL
        # Azure SQL requires encryption - use connection string format for pymssql 2.3+
        # This improves upon TDS-only approach by being more explicit
        if os.getenv("MSSQL_ENCRYPT", "true").lower() == "true":
            config["server"] += ";Encrypt=yes;TrustServerCertificate=no"
    else:
        # For non-Azure connections, respect the MSSQL_ENCRYPT setting
        # Use connection string format in addition to TDS version for better compatibility
        encrypt_str = os.getenv("MSSQL_ENCRYPT", "false")
        if encrypt_str.lower() == "true":
            config["tds_version"] = "7.4"  # Keep existing TDS approach
            config["server"] += ";Encrypt=yes;TrustServerCertificate=yes"  # Add explicit setting

    # Windows Authentication support (Issue #7)
    use_windows_auth = os.getenv("MSSQL_WINDOWS_AUTH", "false").lower() == "true"

    if use_windows_auth:
        # For Windows authentication, user and password are not required
        if not config["database"]:
            logger.error("MSSQL_DATABASE is required")
            raise ValueError("Missing required database configuration")
        # Remove user and password for Windows auth
        config.pop("user", None)
        config.pop("password", None)
        logger.info("Using Windows Authentication")
    else:
        # SQL Authentication - user and password are required
        if not all([config["user"], config["password"], config["database"]]):
            logger.error("Missing required database configuration. Please check environment variables:")
            logger.error("MSSQL_USER, MSSQL_PASSWORD, and MSSQL_DATABASE are required")
            raise ValueError("Missing required database configuration")

    return config

def get_command():
    """Get the command to execute SQL queries."""
    return os.getenv("MSSQL_COMMAND", "execute_sql")

def normalize_line_endings(query: str) -> str:
    """Normalize line endings to CRLF.

    Tool arguments arrive with LF line breaks, and SQL Server stores the batch
    text verbatim as the definition of procedures, views, functions and
    triggers, which should use CRLF.
    """
    return query.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")

def execute_sql(
    query: Annotated[str, Field(description="The SQL query to execute")],
) -> str:
    """Execute an SQL query on the SQL Server"""
    if not query:
        raise ValueError("Query is required")

    config = get_db_config()
    query = normalize_line_endings(query)

    try:
        conn = pymssql.connect(**config)
        cursor = conn.cursor()
        cursor.execute(query)

        # Whether the statement produced a result set is determined by the driver
        # (cursor.description), not by regexing the query text for "SELECT" - the
        # latter misfires on write statements that merely reference a column or
        # batch a trailing SELECT (e.g. SCOPE_IDENTITY()) after an INSERT.
        if cursor.description and "INFORMATION_SCHEMA.TABLES" in query.upper():
            tables = cursor.fetchall()
            result = ["Tables_in_" + config["database"]]  # Header
            result.extend([table[0] for table in tables])
            conn.commit()
            cursor.close()
            conn.close()
            return "\n".join(result)

        elif cursor.description:
            all_results = []
            result_count = 0

            # Loop through all result sets
            while True:
                rows = cursor.fetchall()
                if rows and cursor.description:
                    result_count += 1
                    columns = [desc[0] for desc in cursor.description]
                    result = [",".join(map(str, row)) for row in rows]

                    # Add separator between result sets if multiple
                    if result_count > 1:
                        all_results.append("")
                        all_results.append(f"=== Result Set {result_count} ===")

                    all_results.append(",".join(columns))
                    all_results.extend(result)

                # Try to move to next result set
                if not cursor.nextset():
                    break

            # Commit even when the batch returned rows: a batch may combine a
            # write with a trailing SELECT (e.g. "INSERT ...; SELECT SCOPE_IDENTITY()").
            conn.commit()
            cursor.close()
            conn.close()

            if all_results:
                return "\n".join(all_results)
            else:
                return "Query executed successfully. No results returned."

        # No result set at all: pure DML/DDL.
        else:
            conn.commit()
            affected_rows = cursor.rowcount
            cursor.close()
            conn.close()
            return f"Query executed successfully. Rows affected: {affected_rows}"

    except Exception as e:
        logger.error(f"Error executing SQL '{query}': {e}")
        return f"Error executing query: {str(e)}"

def read_table(table: str) -> str:
    """Read the first 100 rows of a table."""
    config = get_db_config()
    logger.info(f"Reading table resource: {table}")

    try:
        # Validate table name to prevent SQL injection
        safe_table = validate_table_name(table)

        conn = pymssql.connect(**config)
        cursor = conn.cursor()
        # Use TOP 100 for MSSQL (equivalent to LIMIT in MySQL)
        cursor.execute(f"SELECT TOP 100 * FROM {safe_table}")
        columns = [desc[0] for desc in cursor.description]
        rows = cursor.fetchall()
        result = [",".join(map(str, row)) for row in rows]
        cursor.close()
        conn.close()
        return "\n".join([",".join(columns)] + result)

    except Exception as e:
        logger.error(f"Database error reading table {table}: {str(e)}")
        raise RuntimeError(f"Database error: {str(e)}")

# Initialize server (mcp>=2: high-level MCPServer, successor of FastMCP)
app = MCPServer("mssql_mcp_server")

# The tool name stays configurable via MSSQL_COMMAND so that several instances
# (e.g. dev/prod) can be told apart by the client.
app.add_tool(execute_sql, name=get_command(), structured_output=False)

# Tables are exposed as a resource template; the table name is part of the URI.
app.resource(
    "mssql://{table}/data",
    name="table_data",
    description="First 100 rows of a table",
    mime_type="text/plain",
)(read_table)

async def main():
    """Main entry point to run the MCP server."""
    logger.info("Starting MSSQL MCP server...")
    config = get_db_config()
    # Log connection info without exposing sensitive data
    server_info = config['server']
    if 'port' in config:
        server_info += f":{config['port']}"
    user_info = config.get('user', 'Windows Auth')
    logger.info(f"Database config: {server_info}/{config['database']} as {user_info}")

    try:
        await app.run_stdio_async()
    except Exception as e:
        logger.error(f"Server error: {str(e)}", exc_info=True)
        raise

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
