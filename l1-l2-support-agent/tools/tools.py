from datetime import datetime
import os
import json
import logging
from typing import Any

from google.adk.agents import Agent
from google.adk.tools import google_search
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.langchain_tool import LangchainTool
from google.adk.tools.retrieval.vertex_ai_rag_retrieval import VertexAiRagRetrieval
from vertexai.preview import rag
from langchain_community.tools import StackExchangeTool
from langchain_community.utilities import StackExchangeAPIWrapper
from toolbox_core import ToolboxSyncClient

from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ----- Utility Function -----
def get_current_date() -> dict:
    """Get the current date in the format YYYY-MM-DD"""
    return {"current_date": datetime.now().strftime("%Y-%m-%d")}

def convert_anyurl_to_string(obj: Any) -> Any:
    """
    Recursively convert AnyUrl objects to strings to fix JSON serialization issues.
    This is a workaround for the AnyUrl serialization bug in the ADK.
    """
    if isinstance(obj, dict):
        return {k: convert_anyurl_to_string(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_anyurl_to_string(i) for i in obj]
    elif hasattr(obj, "__str__") and type(obj).__name__ == "AnyUrl":
        return str(obj)
    return obj

def safe_json_dumps(data: Any) -> str:
    """
    Safely serialize data to JSON, handling AnyUrl objects.
    """
    try:
        converted_data = convert_anyurl_to_string(data)
        return json.dumps(converted_data)
    except Exception as e:
        logger.error(f"Error serializing data: {e}")
        # Fallback to string representation
        return str(data)

# ----- Monkey Patch for AnyUrl Issue -----
# This patches the issue at runtime without modifying the installed package

try:
    import google.genai._api_client as api_client
    
    # Store the original method
    original_method = None
    if hasattr(api_client, 'HttpRequest'):
        # Find the method that handles JSON serialization
        # This is a defensive approach since the internal structure might change
        logger.info("Applying AnyUrl serialization fix...")
        
        # Create a custom JSON encoder that handles AnyUrl
        class SafeJSONEncoder(json.JSONEncoder):
            def default(self, obj):
                if hasattr(obj, "__str__") and type(obj).__name__ == "AnyUrl":
                    return str(obj)
                return super().default(obj)
        
        # Monkey patch json.dumps to use our safe encoder
        original_json_dumps = json.dumps
        def patched_json_dumps(obj, **kwargs):
            try:
                # Try with our safe encoder first
                kwargs['cls'] = SafeJSONEncoder
                return original_json_dumps(obj, **kwargs)
            except TypeError:
                # Fallback to converting the object first
                converted_obj = convert_anyurl_to_string(obj)
                return original_json_dumps(converted_obj, **kwargs)
        
        # Apply the patch
        json.dumps = patched_json_dumps
        logger.info("AnyUrl serialization fix applied successfully")
        
except ImportError as e:
    logger.warning(f"Could not apply AnyUrl fix: {e}. Manual fix may be required.")

# ----- Initialize Base Tools -----

# Search tools
search_agent = Agent(
    model="gemini-2.5-flash",
    name="search_agent",
    instruction="Focus on finding fintech-related technical solutions and industry best practices.",
    tools=[google_search],
)
search_tool = AgentTool(search_agent)

# StackOverflow tool
stack_exchange_tool = StackExchangeTool(api_wrapper=StackExchangeAPIWrapper())
stackoverflow_tool = LangchainTool(stack_exchange_tool)

# Toolbox for JIRA operations
TOOLBOX_URL = os.getenv("MCP_TOOLBOX_URL", "http://127.0.0.1:5000")
try:
    toolbox = ToolboxSyncClient(TOOLBOX_URL)
    toolbox_tools = toolbox.load_toolset("tickets_toolset")
    logger.info("Toolbox JIRA tools loaded successfully")
except Exception as e:
    logger.error(f"Failed to load toolbox tools: {e}")
    toolbox_tools = []

RAG_CORPUS = os.getenv("RAG_CORPUS")
try:
    fintech_sop_retrieval = VertexAiRagRetrieval(
        name='retrieve_fintech_sops',
        description=(
            'Use this tool to retrieve Standard Operating Procedures (SOPs)'
        ),
        rag_resources=[
            rag.RagResource(
                # Your RAG corpus ID - format: projects/123/locations/us-central1/ragCorpora/456
                rag_corpus=os.environ.get("RAG_CORPUS")
            )
        ],
        similarity_top_k=5,  # Return top 5 most relevant SOP sections
        vector_distance_threshold=0.6,  # Filter out results below 60% similarity
    )
    logger.info("RAG retrieval tool initialized successfully")
except Exception as e:
    logger.error(f"Failed to initialize RAG retrieval tool: {e}")
    fintech_sop_retrieval = None

# ----- Specialized Agent Tools -----

# Incident Analysis Agent - Same as before
incident_analyzer = Agent(
    model="gemini-2.5-flash",
    name="incident_analyzer",
    instruction="""
    You are a senior incident response specialist for a fintech company.
    
    Analyze incoming technical incidents in a clear, conversational manner for technical teams.
    
    When analyzing an incident, provide:
    1. A clear assessment of what type of incident this is (payment, security, API, UI, compliance, trading, etc.)
    2. The business priority level and why (Critical/High/Medium/Low)
    3. Key technical areas to investigate
    4. Any compliance or security concerns
    5. Recommended urgency level for the response team
    
    Be direct and practical. Don't use complex JSON structures.
    
    Priority Guidelines for Fintech:
    - Critical: Payment processing down, security breaches, regulatory compliance failures, trading system outages
    - High: User authentication issues, transaction delays, API rate limiting, database performance issues  
    - Medium: UI bugs, reporting issues, non-critical feature problems, integration hiccups
    - Low: Documentation updates, minor UX improvements, cosmetic issues
    
    Always consider financial impact, customer-facing services, regulatory requirements, and data integrity.
    """,
    tools=[get_current_date],
)
incident_analyzer_tool = AgentTool(incident_analyzer)

# Solution Finder Agent - SOPs + External Solutions ONLY
solution_finder_tools = [search_tool, stackoverflow_tool, get_current_date]
if fintech_sop_retrieval:
    solution_finder_tools.append(fintech_sop_retrieval)

solution_finder = Agent(
    model="gemini-2.5-flash", 
    name="solution_finder",
    instruction="""
    You are a technical solutions expert specializing in fintech incident resolution.
    
    Your job is to find solutions and best practices by:
    1. Checking company SOPs for established procedures (if available)
    2. Finding relevant solutions from StackOverflow and web searches
    3. Providing clear, actionable technical recommendations
    
    Focus on:
    - What the technical steps are to resolve this issue
    - Best practices from the industry
    - Code fixes, configuration changes, or system adjustments needed
    - Any compliance considerations from SOPs
    
    Communicate in plain English with specific technical guidance the team can act on immediately.
    Be practical and focus on the actual resolution steps.
    """,
    tools=solution_finder_tools,
)
solution_finder_tool = AgentTool(solution_finder)

# Ticket Manager Agent - Handle Existing + Create New
ticket_manager = Agent(
    model="gemini-2.5-flash",
    name="ticket_manager", 
    instruction="""
    You are a ticket management specialist for fintech incident response.
    
    Your job is to manage tickets efficiently:
    
    FIRST: Always search for existing active tickets related to this incident
    - Look for similar issues, error patterns, or affected systems
    - Check if there are already open tickets for the same problem
    - Consider similarity scores above 0.7 as highly relevant matches
    
    THEN: Based on what you find:
    
    **If Active Ticket Found:**
    - Provide the ticket details (ID, summary, current status)
    - Explain how this incident relates to the existing ticket
    - Recommend whether to:
      * Add a comment/update to existing ticket
      * Create a new related ticket  
      * Escalate the existing ticket
    
    **If No Active Ticket Found:**
    - Create a new comprehensive JIRA ticket
    - Include clear title with system and impact
    - Add detailed description with technical context
    - Set appropriate priority based on business impact
    - Include reproduction steps and immediate actions
    - Add escalation criteria and compliance considerations
    
    Always communicate clearly:
    - What tickets you found (if any)
    - What action you're taking and why
    - Next steps for the technical team
    
    Focus on making the ticket process efficient so teams don't duplicate work.
    """,
    tools=toolbox_tools + [get_current_date],
)
ticket_manager_tool = AgentTool(ticket_manager)
