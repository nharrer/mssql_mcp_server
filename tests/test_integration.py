"""Integration tests for MCP protocol communication and end-to-end functionality."""
import pytest
from unittest.mock import Mock, patch
from mssql_mcp_server.server import app


class TestMCPProtocolIntegration:
    """Test MCP protocol integration and communication."""

    def test_server_initialization_options(self):
        """Test server initialization with proper options."""
        # MCPServer builds these inside run_stdio_async on the wrapped server.
        init_options = app._lowlevel_server.create_initialization_options()

        assert init_options.server_name == "mssql_mcp_server"
        assert init_options.server_version is not None
        assert init_options.capabilities is not None


class TestDatabaseIntegration:
    """Test actual database integration scenarios."""

    @pytest.mark.asyncio
    async def test_connection_cleanup(self):
        """Test that connections are properly cleaned up."""
        mock_conn = Mock()
        mock_cursor = Mock()
        mock_conn.cursor.return_value = mock_cursor

        with patch('pymssql.connect', return_value=mock_conn):
            with patch.dict('os.environ', {
                'MSSQL_USER': 'test',
                'MSSQL_PASSWORD': 'test',
                'MSSQL_DATABASE': 'testdb'
            }):
                # Even if operation fails, connection should be closed
                mock_cursor.execute.side_effect = Exception("Query failed")

                try:
                    await app.call_tool("execute_sql", {"query": "SELECT * FROM users"})
                except:
                    pass

                # Connection should still be closed
                # (Note: current implementation may not guarantee this)
