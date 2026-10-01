"""Security tests for SQL injection prevention and safe query handling."""
import pytest
from unittest.mock import Mock, patch
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mssql_mcp_server.server import app

DB_ENV = {
    'MSSQL_USER': 'test',
    'MSSQL_PASSWORD': 'test',
    'MSSQL_DATABASE': 'test'
}


class TestSQLInjectionPrevention:
    """Test SQL injection prevention measures."""

    @pytest.mark.asyncio
    async def test_sql_injection_in_table_names(self):
        """Test that SQL injection attempts in table names are blocked."""
        malicious_uris = [
            "mssql://users; DROP TABLE users--/data",
            "mssql://users' OR '1'='1/data",
            "mssql://users/**/UNION/**/SELECT/**/password/data",
            "mssql://users%20OR%201=1/data",
        ]

        with patch('pymssql.connect') as mock_connect, patch.dict('os.environ', DB_ENV):
            for uri in malicious_uris:
                with pytest.raises(ResourceError):
                    await app.read_resource(uri)
            # Rejected before any connection is opened
            mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_safe_query_execution(self):
        """Test that only safe queries are executed."""
        mock_cursor = Mock()
        mock_conn = Mock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.description = [('id',), ('name',)]
        mock_cursor.fetchall.return_value = [(1, 'John'), (2, 'Jane')]

        with patch('pymssql.connect', return_value=mock_conn), patch.dict('os.environ', DB_ENV):
            contents = list(await app.read_resource("mssql://users/data"))

        # Verify the query was escaped properly
        mock_cursor.execute.assert_called_once_with('SELECT TOP 100 * FROM [users]')
        assert contents[0].content == "id,name\n1,John\n2,Jane"
        assert contents[0].mime_type == "text/plain"

    @pytest.mark.asyncio
    async def test_schema_qualified_table(self):
        """Test that schema and table name are escaped separately."""
        mock_cursor = Mock()
        mock_conn = Mock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.description = [('id',)]
        mock_cursor.fetchall.return_value = []

        with patch('pymssql.connect', return_value=mock_conn), patch.dict('os.environ', DB_ENV):
            await app.read_resource("mssql://dbo.users/data")

        mock_cursor.execute.assert_called_once_with('SELECT TOP 100 * FROM [dbo].[users]')

    @pytest.mark.asyncio
    async def test_query_error_handling(self):
        """Test that database errors are returned as text instead of raised."""
        mock_cursor = Mock()
        mock_conn = Mock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.execute.side_effect = Exception("Invalid object name 'users'")

        with patch('pymssql.connect', return_value=mock_conn), patch.dict('os.environ', DB_ENV):
            result = await app.call_tool("execute_sql", {"query": "SELECT * FROM users"})

        assert len(result.content) == 1
        assert result.content[0].text == "Error executing query: Invalid object name 'users'"


class TestInputValidation:
    """Test input validation for all user inputs."""

    @pytest.mark.asyncio
    async def test_tool_argument_validation(self):
        """Test that tool arguments are properly validated."""
        invalid_inputs = [
            {},  # Empty
            {"query": ""},  # Empty query
            {"query": None},  # None query
            {"query": {"$ne": None}},  # NoSQL injection attempt
        ]

        with patch('pymssql.connect') as mock_connect, patch.dict('os.environ', DB_ENV):
            for invalid_input in invalid_inputs:
                with pytest.raises(ToolError):
                    await app.call_tool("execute_sql", invalid_input)
            mock_connect.assert_not_called()


class TestResourceAccessControl:
    """Test resource access control and permissions."""

    @pytest.mark.asyncio
    async def test_tables_not_enumerated(self):
        """Test that tables are only reachable through the template, not listed."""
        assert await app.list_resources() == []

    @pytest.mark.asyncio
    async def test_query_permissions(self):
        """Test that dangerous queries are handled safely."""
        dangerous_queries = [
            "DROP TABLE users",
            "CREATE LOGIN hacker WITH PASSWORD = 'password'",
            "EXEC xp_cmdshell 'dir'",
            "ALTER SERVER ROLE sysadmin ADD MEMBER hacker",
        ]

        mock_cursor = Mock()
        mock_conn = Mock()
        mock_conn.cursor.return_value = mock_cursor
        # The queries are executed (the server does not block them),
        # but errors must be handled gracefully
        mock_cursor.execute.side_effect = Exception("Permission denied")

        with patch('pymssql.connect', return_value=mock_conn), patch.dict('os.environ', DB_ENV):
            for query in dangerous_queries:
                result = await app.call_tool("execute_sql", {"query": query})

                assert len(result.content) == 1
                assert "Error executing query" in result.content[0].text
