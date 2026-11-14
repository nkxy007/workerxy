from __future__ import annotations

import os
import sys
import re
import json

# Add workspace root to path so ai_helper (and other sibling modules) are importable
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from typing import Annotated, List, Optional, TypedDict
import operator
from pydantic import BaseModel, Field
from langgraph.graph import START, END, StateGraph
from langchain_core.messages import AnyMessage, HumanMessage, AIMessage, SystemMessage, ToolMessage
from langchain_core.documents import Document
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from utils.ai_helper import AIHelper, get_models_config
from utils.llm_provider import LLMFactory
from utils.model_registry import get_default_vision_model

# ---------------------------------------------------------------------------
# Data Models (shared by both branches)
# ---------------------------------------------------------------------------

class Device(BaseModel):
    name: str = Field(description="The hostname or name of the device")
    management_ip: Optional[str] = Field(description="Management IP address of the device", default=None)
    brand: str = Field(description="Brand of the device (Cisco, Juniper, etc.)")
    role: Optional[str] = Field(description="Role of the device (Router, Switch, PC, etc.)", default=None)

class Link(BaseModel):
    from_device: str = Field(description="Name of the source device")
    from_interface: str = Field(description="Interface name on the source device")
    to_device: str = Field(description="Name of the destination device")
    to_interface: str = Field(description="Interface name on the destination device")
    link_ip: Optional[str] = Field(description="IP address or subnet of the link", default=None)

class Protocol(BaseModel):
    name: str = Field(description="Name of the protocol (OSPF, BGP, MPLS, VXLAN, etc.)")
    devices: List[str] = Field(description="List of devices participating in the protocol")
    details: str = Field(description="Details such as Area ID, AS Number, VNI, etc.")

# ---------------------------------------------------------------------------
# Image Branch Model
# ---------------------------------------------------------------------------

class FullDesign(BaseModel):
    devices: List[Device] = Field(description="List of all devices in the topology")
    links: List[Link] = Field(description="List of all links between devices")
    protocols: List[Protocol] = Field(description="List of all protocols configured")
    summary: str = Field(description="A high-level summary of the network design")

# ---------------------------------------------------------------------------
# Document Branch Model
# ---------------------------------------------------------------------------

class DesignDocumentInfo(BaseModel):
    """Structured information extracted from a PDF network design document."""
    site_name: Optional[str] = Field(description="The name of the site or project", default=None)
    site_id: Optional[str] = Field(description="The site ID if present", default=None)
    location: Optional[str] = Field(description="Physical location of the site", default=None)
    devices: List[Device] = Field(description="List of devices found in the document", default=[])
    management_subnet: Optional[str] = Field(description="Management subnet in CIDR notation", default=None)
    vlans: Optional[List[int]] = Field(description="VLAN IDs referenced in the document", default=None)
    routing_protocols: Optional[List[str]] = Field(description="Routing protocols mentioned (OSPF, BGP, MPLS, etc.)", default=None)
    dns_servers: Optional[List[str]] = Field(description="DNS server IPs", default=None)
    ntp_servers: Optional[List[str]] = Field(description="NTP server IPs", default=None)
    dhcp_servers: Optional[List[str]] = Field(description="DHCP server IPs", default=None)
    aaa_config: Optional[List[str]] = Field(description="AAA/TACACS/RADIUS configuration notes", default=None)
    links: List[Link] = Field(description="Network links between devices found in the document", default=[])
    protocols: List[Protocol] = Field(description="Detailed protocol configurations found", default=[])
    summary: str = Field(description="High-level summary of the design document content", default="")

# ---------------------------------------------------------------------------
# Table of Contents models  (ToC-aware document branch)
# ---------------------------------------------------------------------------

class ToCEntry(BaseModel):
    """A single entry in the Table of Contents."""
    chapter_title: str = Field(description="Chapter or subchapter title as it appears in the ToC")
    page_number: Optional[int] = Field(description="Printed page number from the ToC (1-based)", default=None)
    pdf_page_index: Optional[int] = Field(description="0-based PDF page index (derived from page_number)", default=None)
    is_subchapter: bool = Field(description="True if this is a sub-section / subchapter", default=False)

class TableOfContents(BaseModel):
    """The Table of Contents extracted from the first pages of a PDF."""
    found: bool = Field(description="True if a Table of Contents page was found", default=False)
    has_page_numbers: bool = Field(description="True if ToC entries include printed page numbers", default=False)
    entries: List[ToCEntry] = Field(description="List of chapter / subchapter entries", default=[])
    toc_pdf_page: int = Field(description="0-based PDF page index where the ToC was found", default=0)

# ---------------------------------------------------------------------------
# Model resolution functions used by the RAG extraction steps.
# Override by setting RAG_LLM / RAG_EMBEDDING environment variables or config.
# ---------------------------------------------------------------------------
_config = get_models_config()
RAG_LLM: str = os.environ.get("RAG_LLM", _config.get("rag_llm_image", "gpt-5.6-terra"))

def get_rag_model_name(config: Optional[RunnableConfig] = None, state: Optional[InterpretorState] = None) -> str:
    """Resolve the RAG LLM model name dynamically from config, state, env, or config file."""
    configurable = (config or {}).get("configurable", {}) if config else {}
    if configurable.get("rag_llm"):
        return configurable["rag_llm"]
    if configurable.get("model_name") and configurable.get("model_name") not in ("openai", "openai-big"):
        return configurable["model_name"]
    if state and state.get("model_name") and state.get("model_name") not in ("openai", "openai-big"):
        return state["model_name"]
    env_rag = os.environ.get("RAG_LLM")
    if env_rag:
        return env_rag
    return get_models_config().get("rag_llm_image", "gpt-5.6-terra")

def get_rag_embedding_model(config: Optional[RunnableConfig] = None, state: Optional[InterpretorState] = None) -> str:
    """Resolve the RAG embedding model name dynamically from config, env, or config file."""
    configurable = (config or {}).get("configurable", {}) if config else {}
    if configurable.get("rag_embedding"):
        return configurable["rag_embedding"]
    env_emb = os.environ.get("RAG_EMBEDDING")
    if env_emb:
        return env_emb
    return get_models_config().get("rag_embedding_model", "text-embedding-3-small")

def load_document(doc_path: str) -> List[Document]:
    """Load a network design document supporting PDF (.pdf) and Word (.docx, .doc).
    
    Returns a list of Document objects with page_content and metadata.
    """
    if not os.path.exists(doc_path):
        raise FileNotFoundError(f"Document not found: {doc_path}")

    ext = os.path.splitext(doc_path)[1].lower()
    if ext == ".pdf":
        from langchain_community.document_loaders import PyPDFLoader
        loader = PyPDFLoader(doc_path)
        return loader.load()
    elif ext in (".docx", ".doc"):
        # Try Docx2txtLoader first
        try:
            from langchain_community.document_loaders import Docx2txtLoader
            loader = Docx2txtLoader(doc_path)
            docs = loader.load()
            if docs:
                return docs
        except Exception as e:
            print(f"[load_document] Docx2txtLoader fallback ({e}), parsing via python-docx...")

        # Fallback using python-docx
        import docx
        doc = docx.Document(doc_path)
        sections_text: List[str] = []
        current_chunk: List[str] = []
        for para in doc.paragraphs:
            text = para.text.strip()
            if not text:
                continue
            if para.style and para.style.name and para.style.name.startswith("Heading") and current_chunk:
                sections_text.append("\n".join(current_chunk))
                current_chunk = [text]
            else:
                current_chunk.append(text)
        if current_chunk:
            sections_text.append("\n".join(current_chunk))

        for table in doc.tables:
            table_lines: List[str] = []
            for row in table.rows:
                row_text = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if row_text:
                    table_lines.append(" | ".join(row_text))
            if table_lines:
                sections_text.append("Table Data:\n" + "\n".join(table_lines))

        if not sections_text:
            sections_text = [f"Empty Word document: {os.path.basename(doc_path)}"]

        return [
            Document(page_content=sec, metadata={"source": doc_path, "page": i + 1})
            for i, sec in enumerate(sections_text)
        ]
    else:
        from langchain_community.document_loaders import TextLoader
        loader = TextLoader(doc_path)
        return loader.load()

# ToC-aware reader constants
TOC_SCAN_PAGES: int = 10      # Max PDF / Doc pages/sections to scan when looking for a Table of Contents
MAX_TOC_ITERATIONS: int = 10  # Max ReAct loop iterations in read_design_document_with_toc

# ---------------------------------------------------------------------------
# Comprehensive search topics for RAG-based document extraction
# ---------------------------------------------------------------------------

SEARCH_TOPICS = [
    # Identity & Location
    "site name, site ID, project name, customer name, location, address, timezone",

    # Devices & Hardware
    "network devices, hostnames, management IP addresses, device vendor, device model, device role (router, switch, firewall, load balancer, server)",

    # IP Addressing & Subnets
    "IP addressing scheme, subnets, supernets, CIDR, IPv4, IPv6, address plan, management subnet",

    # VLANs & Layer 2
    "VLANs, VLAN IDs, trunking, access ports, STP, MSTP, RSTP, 802.1Q, port-channels, LACP, bonding",

    # Routing Protocols (IGP)
    "OSPF, OSPF area, OSPF process ID, EIGRP, ISIS, RIP, static routes, default route, redistribution",

    # Routing Protocols (BGP)
    "BGP, eBGP, iBGP, AS number, ASN, BGP neighbors, route reflector, BGP communities, BGP policy, prefix filtering",

    # MPLS & Segment Routing
    "MPLS, LDP, RSVP, MPLS-TE, traffic engineering, segment routing, SR-MPLS, SRv6, LSP, VRF, route distinguisher, route target",

    # Layer 3 VPN & VRF
    "L3VPN, VRF, MPLS VPN, route distinguisher RD, route target RT, inter-VRF routing, VRF-lite",

    # Layer 2 VPN & EVPN
    "EVPN, BGP EVPN, L2VPN, VPLS, VPWS, pseudowire, MAC-VRF, IP-VRF, EVPN type 2, EVPN type 5",

    # VXLAN & Overlay Fabrics
    "VXLAN, VNI, VTEP, NVE, underlay, overlay, spine-leaf, fabric, BGP EVPN VXLAN, flood-and-learn",

    # Tunnels (GRE, IPsec, etc.)
    "GRE tunnel, IPsec, IKE, ISAKMP, tunnel source, tunnel destination, DMVPN, FlexVPN, mGRE, crypto map, IPsec profile",

    # SD-WAN
    "SD-WAN, SDWAN, vEdge, vSmart, vBond, vManage, Cisco SDWAN, Viptela, Meraki, Fortinet SD-WAN, underlay WAN, overlay SD-WAN, ZTP, OMP",

    # Wireless & WLAN
    "wireless, WLAN, WiFi, SSID, WLC, access point, AP, 802.11, RF, radio, band, channel",

    # Firewalls & Security
    "firewall, ACL, access control list, zone, policy, NAT, PAT, security group, ZBFW, ASA, Palo Alto, FortiGate, inspection, DMZ",

    # Load Balancing & HA
    "load balancer, F5, NSX, VIP, pool, health check, HSRP, VRRP, GLBP, failover, high availability, redundancy, clustering",

    # QoS & Traffic Engineering
    "QoS, DSCP, CoS, traffic shaping, policing, queuing, CBWFQ, priority queue, marking, classification",

    # Multicast
    "multicast, PIM, IGMP, RP, rendezvous point, SSM, ASM, multicast group, mVPN",

    # Management Services
    "DNS servers, NTP servers, DHCP servers, syslog servers, SNMP servers, SNMP community, SNMP v3, flow exporter, NetFlow, IPFIX",

    # Authentication & AAA
    "AAA, TACACS+, RADIUS, LDAP, 802.1X, authentication, authorization, accounting, ISE, ClearPass",

    # Network Links & Physical Connectivity
    "network links, point-to-point links, interface IP, link subnet, uplink, downlink, WAN link, bandwidth, circuit ID, provider",

    # Network Topology Summary
    "network topology overview, design summary, architecture description, site purpose, network diagram",
]

# ---------------------------------------------------------------------------
# State definition (unified for both branches)
# ---------------------------------------------------------------------------

class InterpretorState(TypedDict):
    messages: Annotated[List[AnyMessage], operator.add]
    # Image branch
    image_path: str
    model_name: str
    api_key: str
    result: Optional[FullDesign]
    # Document branch
    document_path: Optional[str]
    document_result: Optional[DesignDocumentInfo]
    # ToC-aware document branch
    toc: Optional[TableOfContents]
    matched_chapters: Optional[List[ToCEntry]]
    # Shared
    error: Optional[str]
    fresh_run: Optional[bool]
    cached_result_found: Optional[bool]

# ---------------------------------------------------------------------------
# Image Branch Prompt
# ---------------------------------------------------------------------------

VISION_PROMPT = """
Analyze the provided network diagram and extract all relevant details. 
Return your findings in the following JSON format:

{
  "devices": [
    {
      "name": "device hostname",
      "management_ip": "IP if present",
      "brand": "Cisco/Juniper/etc",
      "role": "Router/Switch/etc"
    }
  ],
  "links": [
    {
      "from_device": "device name",
      "from_interface": "interface name",
      "to_device": "device name",
      "to_interface": "interface name",
      "link_ip": "IP address if present"
    }
  ],
  "protocols": [
    {
      "name": "OSPF/BGP/etc",
      "devices": ["list of devices"],
      "details": "Area X, ASN Y, etc"
    }
  ],
  "summary": "High-level overview of the topology"
}

IMPORTANT: Ensure all keys are present. If links or protocols are not found, return empty lists. Use 'name' for the device name/hostname.
"""

# ---------------------------------------------------------------------------
# Node 1 (shared entry): detect_input_type
# ---------------------------------------------------------------------------

def detect_input_type(state: InterpretorState) -> dict:
    """Detect whether the input is a network diagram image or a PDF/Word design document
    and populate the appropriate state path field."""
    # Already determined upstream
    if state.get("document_path") or state.get("image_path"):
        return {}

    last_msg = state["messages"][-1]
    content = str(last_msg.content)

    doc_match = re.search(r"(/[^\s]+\.(?:pdf|docx|doc))", content, re.IGNORECASE)
    img_match = re.search(r"(/[^\s]+\.(?:png|jpg|jpeg))", content, re.IGNORECASE)

    fresh_run = "--fresh" in content

    def check_cache(file_path: str, is_doc: bool):
        if fresh_run:
            return None
        basename = os.path.basename(file_path)
        cache_path = os.path.expanduser(f"~/.net-deepagent/design/{basename}.json")
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r") as f:
                    data = json.load(f)
                return data, cache_path
            except Exception as e:
                print(f"Failed to load cache from {cache_path}: {e}")
        return None

    if doc_match:
        doc_path = doc_match.group(1)
        cache_res = check_cache(doc_path, True)
        if cache_res:
            data, cache_path = cache_res
            doc_result = DesignDocumentInfo(**data)
            return {
                "document_path": doc_path,
                "document_result": doc_result,
                "cached_result_found": True,
                "messages": [AIMessage(content=f"Loaded cached design document result from {cache_path}\nSummary: {doc_result.summary}")]
            }
        return {"document_path": doc_path, "fresh_run": fresh_run}

    elif img_match:
        img_path = img_match.group(1)
        cache_res = check_cache(img_path, False)
        if cache_res:
            data, cache_path = cache_res
            result = FullDesign(**data)
            return {
                "image_path": img_path,
                "result": result,
                "cached_result_found": True,
                "messages": [AIMessage(content=f"Loaded cached image design result from {cache_path}\nSummary: {result.summary}")]
            }
        return {"image_path": img_path, "fresh_run": fresh_run}

    return {"error": "No image (.png/.jpg/.jpeg) or document (.pdf/.docx/.doc) path found in message"}


def route_by_input_type(state: InterpretorState) -> str:
    """Conditional router: send to the image branch or the document branch."""
    if state.get("error"):
        return END
    if state.get("cached_result_found"):
        return END
    if state.get("document_path"):
        return "read_table_of_contents"
    return "extract_context"

# ---------------------------------------------------------------------------
# Image Branch Nodes (unchanged logic)
# ---------------------------------------------------------------------------

def extract_context(state: InterpretorState):
    """Extract image path from the last message if not already set."""
    if state.get("image_path"):
        return {}

    last_msg = state["messages"][-1]
    if hasattr(last_msg, "content"):
        content = last_msg.content
        match = re.search(r"(/[^\s]+\.(?:png|jpg|jpeg))", content, re.IGNORECASE)
        if match:
            return {"image_path": match.group(1)}

    return {"error": "Could not find image path in message"}


def interpret_image(state: InterpretorState, config: RunnableConfig):
    """Analyze the image using AIHelper and return the findings."""
    if state.get("error"):
        return {}

    image_path = state.get("image_path")

    configurable = config.get("configurable", {})
    model_name = configurable.get("vision_model") or configurable.get("model_name") or get_default_vision_model()
    api_key = configurable.get("api_key")

    if not image_path or not os.path.exists(image_path):
        return {"error": f"Image path {image_path} does not exist",
                "messages": [AIMessage(content=f"Error: Image path {image_path} not found.")]}

    ai_helper = AIHelper(api_key, model=model_name)
    try:
        print(f"Interpreting image {image_path} with model {model_name}...")
        encoded_image = ai_helper.encode_image(image_path)
        image_type = "png"
        if image_path.lower().endswith((".jpg", ".jpeg")):
            image_type = "jpeg"

        analysis_result = ai_helper.get_image_analysis(encoded_image, VISION_PROMPT,
                                                        temperature=0.5, image_type=image_type)
        return {"messages": [AIMessage(content=analysis_result)]}
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"error": str(e),
                "messages": [AIMessage(content=f"Error during analysis: {str(e)}")]}


def parse_structured_data(state: InterpretorState):
    """Parse the LLM output into the FullDesign model."""
    if state.get("error"):
        return {}

    last_message = state["messages"][-1]
    content = last_message.content

    try:
        content_str = str(content)
        if "```json" in content_str:
            json_str = content_str.split("```json")[1].split("```")[0].strip()
        elif "```" in content_str:
            json_str = content_str.split("```")[1].split("```")[0].strip()
        else:
            match = re.search(r'(\{.*\})', content_str, re.DOTALL)
            if match:
                json_str = match.group(1)
            else:
                json_str = content_str

        data = json.loads(json_str)

        # Manual fix for common aliases
        if "devices" in data:
            for dev in data["devices"]:
                if "hostname" in dev and "name" not in dev:
                    dev["name"] = dev["hostname"]

        for key in ["devices", "links", "protocols"]:
            if key not in data:
                data[key] = []
        if "summary" not in data:
            data["summary"] = "No summary provided."

        result = FullDesign(**data)
        
        image_path = state.get("image_path", "")
        if image_path:
            basename = os.path.basename(image_path)
            cache_dir = os.path.expanduser("~/.net-deepagent/design")
            os.makedirs(cache_dir, exist_ok=True)
            cache_path = os.path.join(cache_dir, f"{basename}.json")
            try:
                with open(cache_path, "w") as f:
                    json.dump(result.model_dump(), f, indent=2)
            except Exception as e:
                print(f"Failed to save cache to {cache_path}: {e}")

        summary_msg = (
            f"Design Interpretation Complete.\n"
            f"Summary: {result.summary}\n"
            f"Devices: {len(result.devices)}, Links: {len(result.links)}, "
            f"Protocols: {len(result.protocols)}\n"
            f"entire design json: {json_str}\n"
        )
        return {"result": result, "messages": [AIMessage(content=summary_msg)]}
    except Exception as e:
        print(f"Structured parsing failed: {e}")
        return {"messages": [AIMessage(
            content=f"Note: Could not parse output into fully structured data ({str(e)}), "
                    "but raw analysis is available in previous message."
        )]}

# ---------------------------------------------------------------------------
# Document Branch Node
# ---------------------------------------------------------------------------

def read_design_document(state: InterpretorState, config: RunnableConfig) -> dict:
    """Read a PDF design document and extract structured network design information.

    Strategy: RAG (Chroma vector store) as primary approach for reliability and
    token efficiency on large documents. Falls back to page-by-page extraction
    if the vector store cannot be built.
    """
    doc_path = state.get("document_path")
    if not doc_path or not os.path.exists(doc_path):
        return {"error": f"Document not found: {doc_path}",
                "messages": [AIMessage(content=f"Error: Document path '{doc_path}' not found.")]}

    configurable = config.get("configurable", {})
    rag_model = get_rag_model_name(config, state)
    embedding_model = get_rag_embedding_model(config, state)
    api_key = configurable.get("api_key") or state.get("api_key")

    from trustcall import create_extractor

    print(f"Loading design document: {doc_path} (RAG_LLM: {rag_model}, Embedding: {embedding_model})")
    documents = load_document(doc_path)
    print(f"Loaded {len(documents)} pages/sections from {doc_path}")

    design_details: dict = {}
    llm_extractor = LLMFactory.get_llm(rag_model, api_key=api_key)
    schema_extractor = create_extractor(
        llm_extractor,
        tools=[DesignDocumentInfo],
        tool_choice="DesignDocumentInfo"
    )

    # ------------------------------------------------------------------
    # PRIMARY: RAG approach — chunk → embed → similarity search → extract
    # ------------------------------------------------------------------
    rag_succeeded = False
    try:
        from langchain_chroma import Chroma
        from langchain_text_splitters import RecursiveCharacterTextSplitter

        emb_provider = LLMFactory._determine_provider(embedding_model)
        emb_slug = re.sub(r'[^a-zA-Z0-9_-]', '_', embedding_model)
        vector_db_path = os.path.join(doc_path.rsplit(".", 1)[0] + "_vector_db", f"{emb_provider}_{emb_slug}")
        os.makedirs(vector_db_path, exist_ok=True)

        text_splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=100)
        chunks = text_splitter.split_documents(documents)

        embeddings = LLMFactory.get_embeddings(embedding_model, api_key=api_key)

        # Load existing store or create a new one
        try:
            vector_store = Chroma(persist_directory=vector_db_path,
                                  embedding_function=embeddings)
            if not vector_store.get(limit=1)["ids"]:
                raise ValueError("Vector store is empty, needs to be created.")
            print(f"Loaded existing vector store from {vector_db_path}.")
        except Exception:
            print(f"Creating new vector store at {vector_db_path}...")
            vector_store = Chroma.from_documents(chunks, embeddings,
                                                 persist_directory=vector_db_path)
            meta_path = os.path.join(vector_db_path, "store_meta.json")
            try:
                with open(meta_path, "w") as f:
                    json.dump({
                        "provider": emb_provider,
                        "model": embedding_model,
                        "doc_path": doc_path
                    }, f, indent=2)
            except Exception as meta_err:
                print(f"Note: Could not save store_meta.json: {meta_err}")
            print(f"Vector store created at {vector_db_path}.")

        # Query every topic and collect relevant chunks (deduplicated)
        retrieved_context: list[str] = []
        for topic in SEARCH_TOPICS:
            results = vector_store.similarity_search(topic, k=4)
            retrieved_context.extend([r.page_content for r in results])
        print(f"RAG retrieved {len(retrieved_context)} chunks across {len(SEARCH_TOPICS)} topics.")
        # print(retrieved_context)
        # Deduplicate while preserving order
        seen: set = set()
        unique_context: list[str] = []
        for chunk in retrieved_context:
            if chunk not in seen:
                seen.add(chunk)
                unique_context.append(chunk)

        combined_context = "\n---\n".join(unique_context)
        print(f"RAG retrieved {len(unique_context)} unique chunks across {len(SEARCH_TOPICS)} topics.")

        resp = schema_extractor.invoke({
            "messages": [HumanMessage(
                f"Extract all network design details from the following excerpts of a design document.\n\n"
                f"{combined_context}"
            )]
        })
        if resp.get("responses") and isinstance(resp["responses"][0], DesignDocumentInfo):
            design_details = resp["responses"][0].model_dump()
            rag_succeeded = True
            print("RAG extraction succeeded.")

    except Exception as rag_error:
        print(f"RAG approach failed ({rag_error}), falling back to page-by-page extraction.")

    # ------------------------------------------------------------------
    # FALLBACK: Page-by-page extraction
    # ------------------------------------------------------------------
    if not rag_succeeded:
        print("Running page-by-page extraction fallback...")
        extraction_prompt = (
            "Extract network design details from this document page. "
            "Information already found so far: {existing}\n\n"
            "Page content:\n{page}"
        )
        for i, page in enumerate(documents):
            print(f"  Processing page {i + 1}/{len(documents)}...")
            resp = schema_extractor.invoke({
                "messages": [HumanMessage(
                    extraction_prompt.format(
                        existing=design_details,
                        page=page.page_content
                    )
                )]
            })
            if resp.get("responses") and isinstance(resp["responses"][0], DesignDocumentInfo):
                extracted = resp["responses"][0].model_dump()
                for k, v in extracted.items():
                    if v and k not in design_details:
                        design_details[k] = v
                    elif v and isinstance(v, list) and design_details.get(k):
                        # Merge lists, avoiding duplicates using string key dedup
                        existing_list = design_details[k]
                        merged = {str(item): item for item in existing_list}
                        merged.update({str(item): item for item in v})
                        design_details[k] = list(merged.values())
            # Continue until ALL fields in DesignDocumentInfo have a meaningful value
            # (None, empty list, empty dict all count as still unpopulated)
            def _is_populated(v):
                if v is None:
                    return False
                if isinstance(v, (list, dict)) and len(v) == 0:
                    return False
                return True

            if all(_is_populated(design_details.get(k)) for k in DesignDocumentInfo.model_fields):
                print("  All DesignDocumentInfo fields populated, stopping early.")
                break

    # ------------------------------------------------------------------
    # Build result object
    # ------------------------------------------------------------------
    if not design_details.get("summary"):
        design_details["summary"] = f"Design document: {os.path.basename(doc_path)}"

    # Filter to only fields known by the model
    valid_fields = {k: v for k, v in design_details.items()
                    if k in DesignDocumentInfo.model_fields}

    try:
        doc_result = DesignDocumentInfo(**valid_fields)
        
        basename = os.path.basename(doc_path)
        cache_dir = os.path.expanduser("~/.net-deepagent/design")
        os.makedirs(cache_dir, exist_ok=True)
        cache_path = os.path.join(cache_dir, f"{basename}.json")
        try:
            with open(cache_path, "w") as f:
                json.dump(doc_result.model_dump(), f, indent=2)
        except Exception as e:
            print(f"Failed to save cache to {cache_path}: {e}")
            
    except Exception as e:
        print(f"Could not build DesignDocumentInfo: {e}")
        doc_result = DesignDocumentInfo(summary=f"Partial extraction from {os.path.basename(doc_path)}")

    summary_msg = (
        f"Design Document Analysis Complete.\n"
        f"Site: {doc_result.site_name or 'Unknown'} | "
        f"Location: {doc_result.location or 'N/A'}\n"
        f"Devices: {len(doc_result.devices)}, "
        f"Links: {len(doc_result.links)}, "
        f"Protocols: {len(doc_result.protocols)}\n"
        f"Routing protocols: {', '.join(doc_result.routing_protocols or []) or 'N/A'}\n"
        f"VLANs: {doc_result.vlans or 'N/A'}\n"
        f"Summary: {doc_result.summary}"
    )
    print(summary_msg)
    return {
        "document_result": doc_result,
        "summary": summary_msg
    }

# ---------------------------------------------------------------------------
# ToC-aware document branch: prompts, tool, and nodes
# ---------------------------------------------------------------------------

_TOC_EXTRACTION_SYSTEM_PROMPT = """\
You are reading the first pages of a technical PDF design document.
Find the Table of Contents if it exists. Extract every chapter and subchapter title together
with its printed page number.
- Set has_page_numbers=False if none of the entries carry a page number.
- Return found=False if there is no Table of Contents at all.
- Mark is_subchapter=True for subordinate entries (e.g. '3.1 IP Addressing').
"""

_CHAPTER_MAPPING_SYSTEM_PROMPT = """\
You are given a Table of Contents from a PDF network design document and a user request.
Identify which chapters or subchapters are most likely to contain information relevant to
the user's request.
- Return the exact chapter titles as they appear in the ToC.
- If the user wants a full extraction of all network design data, select all technical chapters.
- Skip chapters that are clearly non-technical: legal notices, revision history, glossary,
  acronym lists, document history, index.
- If unsure about a chapter, include it — over-reading is better than missing data.
"""


@tool
def browse_document_chapter(
    pdf_path: str,
    chapter_title: str,
    page_number: int,
    pages_to_read: int = 6,
    page_offset: int = 0,
) -> str:
    """Read a specific chapter from a design document (PDF, Word) by page or section number.

    Use this tool to navigate directly to a chapter using its Table of Contents page
    number instead of reading the entire document. Returns the raw text of the chapter
    pages. Call this tool once per relevant chapter or subchapter.

    Args:
        pdf_path:      Absolute path to the PDF or Word document.
        chapter_title: The chapter title from the Table of Contents (used for logging).
        page_number:   The printed page/section number from the ToC (1-based, as in the doc).
        pages_to_read: Number of pages/sections to read starting from page_number (default 6).
        page_offset:   Adjustment if document indices are shifted vs printed numbers
                       (default 0; try +1 or -1 if pages look wrong).
    Returns:
        str: Extracted text with '--- Page N (Chapter: ...) ---' markers.
    """
    if not os.path.exists(pdf_path):
        return f"Error: Document not found at '{pdf_path}'."
    try:
        documents = load_document(pdf_path)
        # Convert 1-based printed page number to 0-based index
        pdf_index = max(0, page_number - 1 + page_offset)
        end_index = min(pdf_index + pages_to_read, len(documents))
        pages = documents[pdf_index:end_index]
        if not pages:
            return (
                f"No pages/sections found at index {pdf_index} "
                f"(page_number={page_number}, offset={page_offset}). "
                f"Document has {len(documents)} pages/sections."
            )
        parts = [
            f"--- Page {pdf_index + i + 1} (Chapter: {chapter_title}) ---\n{page.page_content}"
            for i, page in enumerate(pages)
        ]
        print(
            f"[browse_chapter] '{chapter_title}' pg {page_number}: "
            f"read {len(pages)} pages/sections (idx {pdf_index}–{end_index - 1})."
        )
        return "\n\n".join(parts)
    except Exception as e:
        return f"Error reading chapter '{chapter_title}' at page {page_number}: {e}"


def read_table_of_contents(state: InterpretorState, config: RunnableConfig) -> dict:
    """Scan the first TOC_SCAN_PAGES of the document to find and extract the Table of Contents.

    If a usable ToC (found=True, has_page_numbers=True, >=2 entries) is found it is stored
    in state['toc'] and routing proceeds to map_query_to_chapters.
    If no usable ToC is found the state is unchanged and routing falls back to the existing
    read_design_document node (RAG / page-by-page).
    """
    doc_path = state.get("document_path")
    if not doc_path or not os.path.exists(doc_path):
        return {
            "error": f"Document not found: {doc_path}",
            "messages": [AIMessage(content=f"Error: Document path '{doc_path}' not found.")],
        }

    configurable = config.get("configurable", {})
    rag_model = get_rag_model_name(config, state)
    api_key = configurable.get("api_key") or state.get("api_key")

    print(f"[ToC] Scanning first {TOC_SCAN_PAGES} pages of: {doc_path} (RAG_LLM: {rag_model})")
    documents = load_document(doc_path)

    scan_pages = documents[:TOC_SCAN_PAGES]
    first_pages_text = "\n\n".join(
        f"=== PDF Page {i + 1} ===\n{page.page_content}"
        for i, page in enumerate(scan_pages)
    )

    try:
        toc_llm = LLMFactory.get_llm(rag_model, api_key=api_key)
        toc_chain = toc_llm.with_structured_output(TableOfContents)
        toc_result: TableOfContents = toc_chain.invoke([
            SystemMessage(content=_TOC_EXTRACTION_SYSTEM_PROMPT),
            HumanMessage(content=f"Here are the first pages of the document:\n\n{first_pages_text}"),
        ])
    except Exception as e:
        print(f"[ToC] LLM extraction failed ({e}), falling back to RAG/page-by-page.")
        return {}  # No toc in state → route_after_toc sends to read_design_document

    usable = (
        toc_result.found
        and toc_result.has_page_numbers
        and len(toc_result.entries) >= 2
    )

    if usable:
        print(f"[ToC] Found usable ToC with {len(toc_result.entries)} entries.")
        return {
            "toc": toc_result,
            "messages": [
                AIMessage(content=(
                    f"[ToC] Table of Contents detected with {len(toc_result.entries)} chapters. "
                    "Will navigate by chapter."
                ))
            ],
        }

    reason = (
        "not found" if not toc_result.found
        else ("no page numbers" if not toc_result.has_page_numbers
              else "fewer than 2 entries")
    )
    print(f"[ToC] No usable ToC ({reason}), falling back to RAG/page-by-page.")
    return {}  # No toc → fallback


def route_after_toc(state: InterpretorState) -> str:
    """Conditional router after read_table_of_contents.

    Routes to map_query_to_chapters when a usable ToC was found,
    otherwise falls back to the existing RAG / page-by-page read_design_document node.
    """
    if state.get("error"):
        return END
    if state.get("toc"):
        return "map_query_to_chapters"
    return "read_design_document"


class _ChapterMatch(BaseModel):
    """Structured output for chapter-to-query mapping."""
    matched_chapter_titles: List[str] = Field(
        description=(
            "List of chapter/subchapter titles from the ToC that are relevant to the "
            "user's request. Include all technical chapters for a full extraction."
        )
    )


def map_query_to_chapters(state: InterpretorState, config: RunnableConfig) -> dict:
    """Map the user's request to specific ToC chapters.

    Asks the LLM which chapters/subchapters in the Table of Contents are relevant to
    what the user wants to extract. If at least one chapter matches, writes
    state['matched_chapters'] for the ReAct reader. If nothing matches, falls back
    to RAG / page-by-page.
    """
    toc: TableOfContents = state.get("toc")
    if not toc:
        return {}

    configurable = config.get("configurable", {})
    rag_model = get_rag_model_name(config, state)
    api_key = configurable.get("api_key") or state.get("api_key")

    # Use the original user message as the request description
    user_request = "Extract all network design information from this document."
    for msg in state.get("messages", []):
        if isinstance(msg, HumanMessage):
            user_request = str(msg.content)
            break

    toc_text = "\n".join(
        f"{'  ' if entry.is_subchapter else ''}{entry.chapter_title} (page {entry.page_number})"
        for entry in toc.entries
    )

    try:
        mapping_llm = LLMFactory.get_llm(rag_model, api_key=api_key)
        mapping_chain = mapping_llm.with_structured_output(_ChapterMatch)
        match_result: _ChapterMatch = mapping_chain.invoke([
            SystemMessage(content=_CHAPTER_MAPPING_SYSTEM_PROMPT),
            HumanMessage(content=(
                f"User request: {user_request}\n\n"
                f"Table of Contents:\n{toc_text}\n\n"
                "Which chapters should be read?"
            )),
        ])
        matched_titles = set(match_result.matched_chapter_titles)
    except Exception as e:
        print(f"[ToC] Chapter mapping failed ({e}), falling back to RAG/page-by-page.")
        return {}

    matched = [e for e in toc.entries if e.chapter_title in matched_titles]

    if not matched:
        print("[ToC] No chapters matched the query, falling back to RAG/page-by-page.")
        return {}

    print(f"[ToC] Mapped query to {len(matched)} chapters: {[e.chapter_title for e in matched]}")
    return {
        "matched_chapters": matched,
        "messages": [
            AIMessage(content=(
                f"[ToC] Mapped request to {len(matched)} chapters: "
                f"{', '.join(e.chapter_title for e in matched)}"
            ))
        ],
    }


def route_after_mapping(state: InterpretorState) -> str:
    """Conditional router after map_query_to_chapters.

    Routes to the ToC-guided ReAct reader when chapters were matched,
    otherwise falls back to the existing RAG / page-by-page read_design_document node.
    """
    if state.get("error"):
        return END
    if state.get("matched_chapters"):
        return "read_design_document_with_toc"
    return "read_design_document"


def read_design_document_with_toc(state: InterpretorState, config: RunnableConfig) -> dict:
    """ReAct agent loop that reads design document chapters via browse_document_chapter.

    Activates when a usable ToC exists AND at least one chapter was mapped to the user's
    request. The LLM iteratively calls browse_document_chapter for each matched chapter
    (and may follow cross-references to others). After all chapters are read it runs the
    same trustcall structured extractor used by the fallback path to produce
    DesignDocumentInfo.
    """
    doc_path = state.get("document_path")
    toc: TableOfContents = state.get("toc")
    matched_chapters: list = state.get("matched_chapters", [])

    if not doc_path or not os.path.exists(doc_path):
        return {
            "error": f"Document not found: {doc_path}",
            "messages": [AIMessage(content=f"Error: Document path '{doc_path}' not found.")],
        }

    configurable = config.get("configurable", {})
    rag_model = get_rag_model_name(config, state)
    api_key = configurable.get("api_key") or state.get("api_key")

    from trustcall import create_extractor

    # ── Build system prompt ────────────────────────────────────────────────────
    chapters_text = "\n".join(
        f"  - {ch.chapter_title} (page {ch.page_number})" for ch in matched_chapters
    )
    full_toc_text = (
        "\n".join(
            f"{'  ' if ch.is_subchapter else ''}{ch.chapter_title} — page {ch.page_number}"
            for ch in toc.entries
        )
        if toc else ""
    )

    system_prompt = (
        f"You are reading a network design document at: {doc_path}\n\n"
        f"Full Table of Contents:\n{full_toc_text}\n\n"
        "The following chapters have been identified as relevant to the user's request:\n"
        f"{chapters_text}\n\n"
        "Instructions:\n"
        "- Use the browse_document_chapter tool to read each relevant chapter in order.\n"
        "- Read every chapter listed above.\n"
        "- If you find cross-references to other chapters while reading (e.g. 'see Chapter 5'),"
        " call the tool for those chapters too.\n"
        "- Do NOT re-read a chapter or page range you have already read.\n"
        "- Prioritise: device inventory, hostnames, IP addressing, VLANs, routing protocols,"
        " management services, physical links.\n"
        "- Skip clearly non-technical chapters (legal, revision history, glossary, index).\n"
        "- When you have read all relevant chapters, stop calling tools."
    )

    llm = LLMFactory.get_llm(rag_model, api_key=api_key)
    llm_with_tools = llm.bind_tools([browse_document_chapter])

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=(
            f"Please read all relevant chapters from {doc_path} using "
            "the browse_document_chapter tool. Start with the matched chapters "
            "listed in the system prompt."
        )),
    ]

    read_page_starts: set = set()  # guard: skip already-read page anchors
    iterations = 0

    # ── ReAct loop ─────────────────────────────────────────────────────────────
    while iterations < MAX_TOC_ITERATIONS:
        iterations += 1
        print(f"[ToC ReAct] Iteration {iterations}/{MAX_TOC_ITERATIONS} (model: {rag_model})...")

        response = llm_with_tools.invoke(messages)
        messages.append(response)

        tool_calls = getattr(response, "tool_calls", None)
        if not tool_calls:
            print(f"[ToC ReAct] LLM finished after {iterations} iterations.")
            break

        for tc in tool_calls:
            if tc["name"] != "browse_document_chapter":
                continue
            args = tc["args"]
            page_num = args.get("page_number", 0)
            chapter_title = args.get("chapter_title", "?")

            if page_num in read_page_starts:
                tool_content = (
                    f"[Skipped] Chapter '{chapter_title}' at page {page_num} "
                    "was already read."
                )
                print(f"[ToC ReAct] Skipping already-read page {page_num} ({chapter_title}).")
            else:
                read_page_starts.add(page_num)
                tool_content = browse_document_chapter.invoke(args)

            messages.append(ToolMessage(
                content=tool_content,
                tool_call_id=tc["id"],
            ))

    print(
        f"[ToC ReAct] Complete. {len(read_page_starts)} unique chapter starts read "
        f"over {iterations} iterations."
    )

    # ── Structured extraction from gathered chapter texts ──────────────────────
    chapter_texts = [
        msg.content
        for msg in messages
        if isinstance(msg, ToolMessage) and not msg.content.startswith("[Skipped]")
    ]
    combined_text = "\n\n---\n\n".join(chapter_texts)

    llm_extractor = LLMFactory.get_llm(rag_model, api_key=api_key)
    schema_extractor = create_extractor(
        llm_extractor,
        tools=[DesignDocumentInfo],
        tool_choice="DesignDocumentInfo",
    )

    try:
        resp = schema_extractor.invoke({
            "messages": [HumanMessage(
                f"Extract all network design details from the following chapter excerpts "
                f"of a design document.\n\n{combined_text}"
            )]
        })
        if resp.get("responses") and isinstance(resp["responses"][0], DesignDocumentInfo):
            doc_result = resp["responses"][0]
        else:
            doc_result = DesignDocumentInfo(
                summary=f"Partial extraction from {os.path.basename(doc_path)} (ToC-guided)"
            )
    except Exception as e:
        print(f"[ToC ReAct] Structured extraction failed: {e}")
        doc_result = DesignDocumentInfo(
            summary=f"Extraction error for {os.path.basename(doc_path)}: {e}"
        )

    # ── Cache (same location as read_design_document fallback) ─────────────────
    basename = os.path.basename(doc_path)
    cache_dir = os.path.expanduser("~/.net-deepagent/design")
    os.makedirs(cache_dir, exist_ok=True)
    cache_path = os.path.join(cache_dir, f"{basename}.json")
    try:
        with open(cache_path, "w") as f:
            json.dump(doc_result.model_dump(), f, indent=2)
    except Exception as cache_err:
        print(f"Failed to save cache to {cache_path}: {cache_err}")

    summary_msg = (
        f"Design Document Analysis Complete "
        f"(ToC-guided, {len(read_page_starts)} chapters read).\n"
        f"Site: {doc_result.site_name or 'Unknown'} | "
        f"Location: {doc_result.location or 'N/A'}\n"
        f"Devices: {len(doc_result.devices)}, "
        f"Links: {len(doc_result.links)}, "
        f"Protocols: {len(doc_result.protocols)}\n"
        f"Routing protocols: {', '.join(doc_result.routing_protocols or []) or 'N/A'}\n"
        f"VLANs: {doc_result.vlans or 'N/A'}\n"
        f"Summary: {doc_result.summary}"
    )
    print(summary_msg)
    return {
        "document_result": doc_result,
        "messages": [AIMessage(content=summary_msg)],
    }


# ---------------------------------------------------------------------------
# Build the Graph
# ---------------------------------------------------------------------------

workflow = StateGraph(InterpretorState)

# Shared entry node
workflow.add_node("detect_input_type", detect_input_type)

# Image branch nodes
workflow.add_node("extract_context", extract_context)
workflow.add_node("interpret_image", interpret_image)
workflow.add_node("parse_structured_data", parse_structured_data)

# Document branch nodes
workflow.add_node("read_table_of_contents", read_table_of_contents)      # NEW — ToC scanner
workflow.add_node("map_query_to_chapters", map_query_to_chapters)          # NEW — query mapper
workflow.add_node("read_design_document_with_toc", read_design_document_with_toc)  # NEW — ReAct reader
workflow.add_node("read_design_document", read_design_document)            # existing — RAG/page-by-page fallback

# ── Shared entry ─────────────────────────────────────────────────────────────
workflow.add_edge(START, "detect_input_type")
workflow.add_conditional_edges(
    "detect_input_type",
    route_by_input_type,
    {
        "extract_context": "extract_context",
        "read_table_of_contents": "read_table_of_contents",
        END: END,
    }
)

# ── Image branch ─────────────────────────────────────────────────────────────
workflow.add_edge("extract_context", "interpret_image")
workflow.add_edge("interpret_image", "parse_structured_data")
workflow.add_edge("parse_structured_data", END)

# ── Document branch (ToC-aware path) ─────────────────────────────────────────
workflow.add_conditional_edges(
    "read_table_of_contents",
    route_after_toc,
    {
        "map_query_to_chapters": "map_query_to_chapters",
        "read_design_document": "read_design_document",
        END: END,
    }
)
workflow.add_conditional_edges(
    "map_query_to_chapters",
    route_after_mapping,
    {
        "read_design_document_with_toc": "read_design_document_with_toc",
        "read_design_document": "read_design_document",
        END: END,
    }
)
workflow.add_edge("read_design_document_with_toc", END)

# ── Document branch (RAG / page-by-page fallback) ─────────────────────────────
workflow.add_edge("read_design_document", END)

design_interpretor_graph = workflow.compile()

# ---------------------------------------------------------------------------
# Subagent integration helper
# ---------------------------------------------------------------------------

def get_design_interpretor_subagent(
    model_name: str = "openai",
    api_key: str = None,
    rag_llm: str = None,
    rag_embedding: str = None,
    recursion_limit: Optional[int] = None,
    vision_model: str = None,
    **kwargs: Any,
):
    """Return a CompiledSubAgent configuration.

    The subagent supports two input types:
    - Network diagram images (.png, .jpg, .jpeg): extracted via vision model,
      returns a FullDesign with devices, links, protocols and summary.
    - PDF & Word design documents (.pdf, .docx, .doc): uses a three-stage intelligent reading pipeline:
        1. read_table_of_contents — scans the first 10 pages/sections for a Table of Contents.
        2. map_query_to_chapters  — maps the user's request to specific chapters.
        3. read_design_document_with_toc — ReAct loop: LLM calls browse_document_chapter
           to read targeted chapters, then runs structured extraction.
        Falls back to RAG + chunked extraction if no usable ToC is found
        or no chapters can be matched to the query.

    Provide the absolute file path in your prompt message.
    Include '--fresh' to ignore cached results and force a new extraction.
    """
    resolved_rag_llm = rag_llm or kwargs.get("rag_llm")
    resolved_rag_embedding = rag_embedding or kwargs.get("rag_embedding")
    resolved_recursion_limit = (
        recursion_limit
        if recursion_limit is not None
        else kwargs.get("recursion_limit", int(os.environ.get("AGENT_RECURSION_LIMIT", "250")))
    )

    configurable_dict = {
        "model_name": model_name,
        "vision_model": vision_model or get_default_vision_model(),
    }
    if api_key is not None:
        configurable_dict["api_key"] = api_key
    if resolved_rag_llm is not None:
        configurable_dict["rag_llm"] = resolved_rag_llm
    if resolved_rag_embedding is not None:
        configurable_dict["rag_embedding"] = resolved_rag_embedding

    return {
        "name": "design_interpretor",
        "description": (
            "Specialized agent that reads network design documents and converts them into structured data. "
            "Supports: (1) network diagram images (.png/.jpg/.jpeg) — returns devices, links, protocols and summary; "
            "(2) PDF & Word design documents (.pdf/.docx/.doc) — intelligently reads the Table of Contents first, maps the request to "
            "relevant chapters, then navigates directly to those chapters like a human engineer would. "
            "Falls back to full-document RAG extraction when no Table of Contents is available. "
            "Extracts: site info, devices, management IPs, VLANs, routing protocols "
            "(OSPF, BGP, MPLS, EVPN, VXLAN, SD-WAN, GRE/IPsec tunnels, ...), links and a full summary. "
            "Provide the absolute path to the file in your prompt. "
            "Include '--fresh' in your prompt to bypass the cache and force a fresh extraction."
        ),
        "runnable": design_interpretor_graph.with_config({
            "configurable": configurable_dict,
            "recursion_limit": resolved_recursion_limit,
        })
    }

# ---------------------------------------------------------------------------
# CLI test entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import asyncio
    from utils.credentials_helper import get_credential, get_helper
    get_helper()

    async def run_test():
        # Image branch test
        image_path = "test_docs/small_network_diagram.png"
        #if os.path.exists(image_path):
        #    print("\n=== Testing IMAGE branch ===")
        #    initial_state = {
        #        "messages": [HumanMessage(content=f"Analyze this image: {os.path.abspath(image_path)}")],
        #        "image_path": os.path.abspath(image_path),
        #        "model_name": "openai",
        #        "api_key": os.environ.get("OPENAI_API_KEY")
        #    }
        #    async for chunk in design_interpretor_graph.astream(initial_state):
        #        print(chunk)

        # Document branch test
        doc_path = "test_docs/Network_Design_Document_Small_Enterprise_Site.pdf"
        if os.path.exists(doc_path):
            print("\n=== Testing DOCUMENT branch ===")
            doc_state = {
                "messages": [HumanMessage(content=f"Read this design document: {os.path.abspath(doc_path)}")],
                "api_key": os.environ.get("OPENAI_API_KEY"),
            }
            async for chunk in design_interpretor_graph.astream(doc_state):
                print(chunk)

    asyncio.run(run_test())
