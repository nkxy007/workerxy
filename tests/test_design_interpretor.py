import asyncio
import os
import sys
import pytest
from pathlib import Path
from langchain_core.messages import HumanMessage

# Add workspace root to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from graphs.design_interpretor import design_interpretor_graph, FullDesign, DesignDocumentInfo


from utils.credentials_helper import get_credential, get_helper

def _load_api_key():
    """Load the OpenAI API key using CredentialsHelper."""
    get_helper()
    if get_credential("OPENAI_KEY"):
        return True
    return False


# ---------------------------------------------------------------------------
# Test 1: Image branch (existing behaviour, must remain unbroken)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_design_interpretor_image_branch():
    """Verify the image branch routes correctly and returns a FullDesign result."""
    print("\n=== Image Branch Test ===")

    sample_image = str(Path.home() / "workspace" / "agentic" / "test_docs" / "small_network_diagram.png")
    if not os.path.exists(sample_image):
        pytest.skip(f"Sample image not found: {sample_image}")

    if not _load_api_key():
        pytest.skip("OPENAI_API_KEY not available")

    initial_state = {
        "messages": [HumanMessage(content=f"Analyze this network diagram: {sample_image}")],
        "model_name": "openai",
        "api_key": os.environ.get("OPENAI_API_KEY"),
    }

    final_state = await design_interpretor_graph.ainvoke(initial_state)

    print("\n--- Image Branch Results ---")
    if final_state.get("error"):
        print(f"Error: {final_state['error']}")

    if final_state.get("result"):
        result: FullDesign = final_state["result"]
        print(f"Summary: {result.summary}")
        print(f"Devices: {len(result.devices)}, Links: {len(result.links)}, Protocols: {len(result.protocols)}")
        for dev in result.devices:
            print(f"  - {dev.name} ({dev.brand})")
        assert isinstance(result, FullDesign), "Expected FullDesign result from image branch"
    else:
        # Raw analysis is acceptable if structured parsing failed
        last_msg = final_state["messages"][-1].content
        print(f"Raw analysis:\n{last_msg}")
        assert last_msg, "Expected at least a raw analysis message from image branch"


# ---------------------------------------------------------------------------
# Test 2: Document branch (new behaviour)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_design_interpretor_document_branch():
    """Verify the document branch routes correctly and returns a DesignDocumentInfo result."""
    print("\n=== Document Branch Test ===")

    # Look for any PDF in common workspace paths
    candidate_paths = [
        str(Path.home() / "workspace" / "agentic" / "test_docs" / "Network_Design_Document_Small_Enterprise_Site.pdf"),
    ]
    sample_doc = next((p for p in candidate_paths if os.path.exists(p)), None)

    if sample_doc is None:
        pytest.skip(
            "No sample PDF design document found. Place a PDF at one of: "
            + str(candidate_paths)
        )

    if not _load_api_key():
        pytest.skip("OPENAI_API_KEY not available")

    doc_state = {
        "messages": [HumanMessage(
            content=f"Read this network design document and extract all relevant details: {sample_doc}"
        )],
        "api_key": os.environ.get("OPENAI_API_KEY"),
    }

    final_state = await design_interpretor_graph.ainvoke(doc_state)

    print("\n--- Document Branch Results ---")
    if final_state.get("error"):
        print(f"Error: {final_state['error']}")

    assert "document_result" in final_state, "Expected 'document_result' key in final state"
    doc_result: DesignDocumentInfo = final_state["document_result"]
    assert isinstance(doc_result, DesignDocumentInfo), "Expected DesignDocumentInfo object"

    print(f"Site: {doc_result.site_name or 'Unknown'}")
    print(f"Location: {doc_result.location or 'N/A'}")
    print(f"Devices ({len(doc_result.devices)}):")
    for dev in doc_result.devices:
        print(f"  - {dev.name} | IP: {dev.management_ip} | Brand: {dev.brand}")
    print(f"Links: {len(doc_result.links)}")
    print(f"Protocols: {len(doc_result.protocols)}")
    print(f"Routing protocols: {doc_result.routing_protocols}")
    print(f"VLANs: {doc_result.vlans}")
    print(f"Summary: {doc_result.summary}")


# ---------------------------------------------------------------------------
# Test 3: Router correctly identifies input type from message content
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_detect_input_type_routing():
    """Verify detect_input_type correctly sets document_path vs image_path."""
    from graphs.design_interpretor import detect_input_type

    # Test PDF detection
    pdf_state = {
        "messages": [HumanMessage(content="Please read /tmp/my_design.pdf for me")],
        "image_path": "",
        "document_path": "",
        "model_name": "openai",
        "api_key": "test",
        "error": None,
        "result": None,
        "document_result": None,
    }
    result = detect_input_type(pdf_state)
    assert result.get("document_path") == "/tmp/my_design.pdf", \
        f"Expected document_path to be set, got: {result}"
    print("PDF detection: PASS")

    # Test image detection
    img_state = {
        "messages": [HumanMessage(content="Analyze this diagram /tmp/network.png")],
        "image_path": "",
        "document_path": "",
        "model_name": "openai",
        "api_key": "test",
        "error": None,
        "result": None,
        "document_result": None,
    }
    result = detect_input_type(img_state)
    assert result.get("image_path") == "/tmp/network.png", \
        f"Expected image_path to be set, got: {result}"
    print("Image detection: PASS")

    # Test no path
    no_path_state = {
        "messages": [HumanMessage(content="Hello there, no file path here")],
        "image_path": "",
        "document_path": "",
        "model_name": "openai",
        "api_key": "test",
        "error": None,
        "result": None,
        "document_result": None,
    }
    result = detect_input_type(no_path_state)
    assert result.get("error"), f"Expected error when no path found, got: {result}"
    print("No-path error detection: PASS")


# ---------------------------------------------------------------------------
# Test 4: Dynamic RAG_LLM and RAG_EMBEDDING resolution
# ---------------------------------------------------------------------------

def test_rag_model_resolution(monkeypatch):
    """Verify get_rag_model_name and get_rag_embedding_model resolve in correct priority."""
    from graphs.design_interpretor import get_rag_model_name, get_rag_embedding_model

    # 1. Default fallback
    monkeypatch.delenv("RAG_LLM", raising=False)
    monkeypatch.delenv("RAG_EMBEDDING", raising=False)
    assert get_rag_model_name() in ("gpt-5.6-terra", "gpt-4o-mini", "gpt-4o")
    assert get_rag_embedding_model() == "text-embedding-3-small"

    # 2. Environment variable override
    monkeypatch.setenv("RAG_LLM", "claude-sonnet-4-5-20250929")
    monkeypatch.setenv("RAG_EMBEDDING", "models/embedding-001")
    assert get_rag_model_name() == "claude-sonnet-4-5-20250929"
    assert get_rag_embedding_model() == "models/embedding-001"

    # 3. State override
    state_override = {"model_name": "gemini-3.0-flash"}
    assert get_rag_model_name(state=state_override) == "gemini-3.0-flash"

    # 4. Configurable override (highest priority)
    config_override = {"configurable": {"rag_llm": "deepseek-chat", "rag_embedding": "text-embedding-3-large"}}
    assert get_rag_model_name(config=config_override) == "deepseek-chat"
    assert get_rag_embedding_model(config=config_override) == "text-embedding-3-large"


def test_multi_provider_llm_factory_integration():
    """Verify that different RAG_LLM providers can be instantiated via LLMFactory."""
    from utils.llm_provider import LLMFactory
    from langchain_openai import ChatOpenAI
    from langchain_anthropic import ChatAnthropic
    from langchain_google_genai import ChatGoogleGenerativeAI

    # OpenAI
    openai_llm = LLMFactory.get_llm("gpt-4o", api_key="sk-test")
    assert isinstance(openai_llm, ChatOpenAI)

    # Anthropic Claude
    claude_llm = LLMFactory.get_llm("claude-sonnet-4-5-20250929", api_key="sk-ant-test")
    assert isinstance(claude_llm, ChatAnthropic)

    # Google Gemini
    gemini_llm = LLMFactory.get_llm("gemini-3.0-flash", api_key="test-key")
    assert isinstance(gemini_llm, ChatGoogleGenerativeAI)


# ---------------------------------------------------------------------------
# Test 5: Word document (.docx / .doc) detection and loading
# ---------------------------------------------------------------------------

def test_detect_input_type_docx():
    """Verify detect_input_type correctly detects .docx and .doc documents."""
    from graphs.design_interpretor import detect_input_type

    docx_state = {
        "messages": [HumanMessage(content="Please review /tmp/network_topology_design.docx for me")],
        "image_path": "",
        "document_path": "",
        "model_name": "openai",
        "api_key": "test",
        "error": None,
        "result": None,
        "document_result": None,
    }
    result = detect_input_type(docx_state)
    assert result.get("document_path") == "/tmp/network_topology_design.docx", \
        f"Expected document_path to be .docx, got: {result}"

    doc_state = {
        "messages": [HumanMessage(content="Here is the site spec: /var/docs/design_v1.doc --fresh")],
        "image_path": "",
        "document_path": "",
        "model_name": "openai",
        "api_key": "test",
        "error": None,
        "result": None,
        "document_result": None,
    }
    result_doc = detect_input_type(doc_state)
    assert result_doc.get("document_path") == "/var/docs/design_v1.doc"
    assert result_doc.get("fresh_run") is True


def test_load_document_docx(tmp_path):
    """Verify load_document properly extracts paragraphs, headings and tables from .docx."""
    from graphs.design_interpretor import load_document
    import docx

    # Create a dummy .docx file
    test_docx_path = str(tmp_path / "sample_network_design.docx")
    doc = docx.Document()
    doc.add_heading("Chapter 1: Network Overview", level=1)
    doc.add_paragraph("This site contains 2 Cisco Catalyst 9300 core switches (SW-CORE-01 and SW-CORE-02).")
    doc.add_paragraph("Management subnet is 10.100.1.0/24 with VLAN 100 for MGMT.")

    # Add a table
    table = doc.add_table(rows=1, cols=3)
    hdr_cells = table.rows[0].cells
    hdr_cells[0].text = "Device"
    hdr_cells[1].text = "IP Address"
    hdr_cells[2].text = "Role"

    row_cells = table.add_row().cells
    row_cells[0].text = "R1-WAN"
    row_cells[1].text = "10.100.1.1"
    row_cells[2].text = "Edge Router"

    doc.save(test_docx_path)

    # Load using our loader
    documents = load_document(test_docx_path)
    assert len(documents) > 0
    full_content = "\n".join(d.page_content for d in documents)

    assert "SW-CORE-01" in full_content
    assert "10.100.1.0/24" in full_content
    assert "R1-WAN" in full_content
    print("DOCX loading test: PASS")


def test_subagent_rag_config_forwarding():
    """Verify get_design_interpretor_subagent properly embeds rag_llm and rag_embedding in config."""
    from graphs.design_interpretor import get_design_interpretor_subagent

    subagent = get_design_interpretor_subagent(
        model_name="claude-sonnet-4-5-20250929",
        rag_llm="gemini-3.0-flash",
        rag_embedding="models/embedding-001",
        vision_model="gemini-3.5-flash",
    )
    assert subagent["name"] == "design_interpretor"
    config = subagent["runnable"].config.get("configurable", {})
    assert config.get("rag_llm") == "gemini-3.0-flash"
    assert config.get("rag_embedding") == "models/embedding-001"
    assert config.get("model_name") == "claude-sonnet-4-5-20250929"
    assert config.get("vision_model") == "gemini-3.5-flash"
    assert "api_key" not in config
    assert subagent["runnable"].config.get("recursion_limit") == 250
    print("Subagent RAG config forwarding test: PASS")


def test_subagent_recursion_limit_configuration():
    """Verify both compiled subagents properly configure custom recursion limits."""
    from graphs.design_interpretor import get_design_interpretor_subagent
    from graphs.network_operator.subagent_bridge import get_datacenter_subagent

    # 1. Custom recursion limit on design interpretor
    di_subagent = get_design_interpretor_subagent(recursion_limit=500)
    assert di_subagent["runnable"].config.get("recursion_limit") == 500

    # 2. Custom recursion limit on datacentre subagent
    dc_subagent = get_datacenter_subagent(tools=[], recursion_limit=500)
    # The middle runnable in the pipeline is the compiled graph with recursion_limit bound
    middle_step = dc_subagent["runnable"].middle[0]
    assert middle_step.config.get("recursion_limit") == 500
    print("Subagent custom recursion limit test: PASS")


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

async def _run_all():
    await test_detect_input_type_routing()
    test_detect_input_type_docx()
    test_rag_model_resolution(pytest.MonkeyPatch())
    test_multi_provider_llm_factory_integration()
    test_subagent_rag_config_forwarding()
    test_subagent_recursion_limit_configuration()
    await test_design_interpretor_image_branch()
    await test_design_interpretor_document_branch()

if __name__ == "__main__":
    asyncio.run(_run_all())
