import pytest
from unittest.mock import Mock, patch
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mssql_mcp_server.server import app, normalize_line_endings

DB_ENV = {
    'MSSQL_USER': 'test',
    'MSSQL_PASSWORD': 'test',
    'MSSQL_DATABASE': 'test'
}

def make_connection(cursor):
    """Return a mock connection whose cursor() yields the given cursor."""
    conn = Mock()
    conn.cursor.return_value = cursor
    return conn

def test_server_initialization():
    """Test that the server initializes correctly."""
    assert app.name == "mssql_mcp_server"

@pytest.mark.asyncio
async def test_list_tools():
    """Test that list_tools returns expected tools."""
    tools = await app.list_tools()
    assert len(tools) == 1
    assert tools[0].name == "execute_sql"
    assert "query" in tools[0].input_schema["properties"]
    assert tools[0].input_schema["required"] == ["query"]
    # Plain text results only, no structured output
    assert tools[0].output_schema is None

@pytest.mark.asyncio
async def test_list_resource_templates():
    """Test that tables are exposed through a resource template."""
    templates = await app.list_resource_templates()
    assert len(templates) == 1
    assert templates[0].uri_template == "mssql://{table}/data"
    assert templates[0].mime_type == "text/plain"

@pytest.mark.asyncio
async def test_call_tool_invalid_name():
    """Test calling a tool with an invalid name."""
    with pytest.raises(ToolError, match="Unknown tool"):
        await app.call_tool("invalid_tool", {})

@pytest.mark.asyncio
async def test_call_tool_missing_query():
    """Test calling execute_sql without a query."""
    with pytest.raises(ToolError, match="Field required"):
        await app.call_tool("execute_sql", {})

@pytest.mark.asyncio
async def test_call_tool_empty_query():
    """Test calling execute_sql with an empty query."""
    with pytest.raises(UnexpectedToolError) as exc_info:
        await app.call_tool("execute_sql", {"query": ""})
    assert "Query is required" in str(exc_info.value.__cause__)

@pytest.mark.asyncio
async def test_call_tool_multiple_result_sets():
    """Test that all result sets of a batch are returned and committed."""
    cursor = Mock()
    cursor.description = [('id',)]
    cursor.fetchall.side_effect = [[(1,), (2,)], [(3,)]]
    cursor.nextset.side_effect = [True, None]
    conn = make_connection(cursor)

    with patch('pymssql.connect', return_value=conn), patch.dict('os.environ', DB_ENV):
        result = await app.call_tool("execute_sql", {"query": "SELECT 1; SELECT 2"})

    assert result.structured_content is None
    assert result.content[0].text == "id\n1\n2\n\n=== Result Set 2 ===\nid\n3"
    conn.commit.assert_called_once()

@pytest.mark.asyncio
async def test_call_tool_dml():
    """Test that statements without a result set report the affected rows."""
    cursor = Mock()
    cursor.description = None
    cursor.rowcount = 3
    conn = make_connection(cursor)

    with patch('pymssql.connect', return_value=conn), patch.dict('os.environ', DB_ENV):
        result = await app.call_tool("execute_sql", {"query": "UPDATE t SET x = 1"})

    assert result.content[0].text == "Query executed successfully. Rows affected: 3"
    conn.commit.assert_called_once()

@pytest.mark.asyncio
async def test_call_tool_normalizes_line_endings():
    """Test that the query is sent to the server with CRLF line endings."""
    cursor = Mock()
    cursor.description = None
    cursor.rowcount = 0
    conn = make_connection(cursor)

    with patch('pymssql.connect', return_value=conn), patch.dict('os.environ', DB_ENV):
        await app.call_tool("execute_sql", {"query": "CREATE VIEW v AS\nSELECT 1 AS x\n"})

    cursor.execute.assert_called_once_with("CREATE VIEW v AS\r\nSELECT 1 AS x\r\n")

def test_normalize_line_endings():
    """Test that LF, CR and CRLF all end up as CRLF."""
    assert normalize_line_endings("a\nb\r\nc\rd") == "a\r\nb\r\nc\r\nd"
    assert normalize_line_endings("a\r\n\r\nb") == "a\r\n\r\nb"
    assert normalize_line_endings("no breaks") == "no breaks"
