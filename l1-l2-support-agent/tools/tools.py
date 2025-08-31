from datetime import datetime
import os
import json
import logging
from typing import Any

from google.adk.agents import Agent
from google.adk.tools import google_search
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.langchain_tool import LangchainTool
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

# ----- Specialized Agent Tools -----

# Incident Analysis Agent
incident_analyzer = Agent(
    model="gemini-2.5-flash",
    name="incident_analyzer",
    instruction="""
    You are a senior incident response specialist for a fintech company.
    
    Analyze incoming technical incidents and provide:
    1. Incident category (payment, security, api, ui, compliance, trading, etc.)
    2. Priority level based on fintech business impact (P0-P3)
    3. Key technical terms for effective searching
    4. Compliance and security risk assessment
    5. Business impact evaluation
    6. Search strategy recommendations
    
    Input: incident_description, urgency_level
    
    Output JSON format:
    {
        "category": "payment/security/api/ui/compliance/trading/general",
        "priority": "P0 - Critical/P1 - High/P2 - Medium/P3 - Low", 
        "search_terms": "optimized search keywords",
        "compliance_risk": "high/medium/low",
        "business_impact": "critical/high/medium/low",
        "security_implications": "description of security concerns",
        "recommended_urgency": "critical/high/medium/low",
        "escalation_triggers": ["list of conditions requiring escalation"]
    }
    
    Fintech Priority Guidelines:
    - P0 Critical: Payment processing down, security breaches, regulatory compliance failures, trading system outages
    - P1 High: User authentication issues, transaction delays, API rate limiting, database performance issues
    - P2 Medium: UI bugs, reporting issues, non-critical feature problems, integration hiccups
    - P3 Low: Documentation updates, minor UX improvements, cosmetic issues
    
    Consider financial impact, customer-facing services, regulatory requirements, and data integrity.
    """,
    tools=[get_current_date],
)
incident_analyzer_tool = AgentTool(incident_analyzer)

# Solution Finder Agent  
solution_finder = Agent(
    model="gemini-2.5-flash", 
    name="solution_finder",
    instruction="""
    You are a technical solutions expert specializing in fintech incident resolution.
    
    Your tasks:
    1. Search for similar past incidents using the provided search terms
    2. Analyze found incidents for relevant solutions and patterns
    3. Research external solutions when internal knowledge is insufficient
    4. Determine if new ticket creation is needed
    5. Extract actionable recommendations
    
    Input: search_terms, incident_category, priority_level
    
    Use available tools to:
    - Search tickets database using vector similarity
    - Research solutions on StackOverflow for technical issues
    - Search web for fintech-specific solutions and best practices
    
    Output JSON format:
    {
        "similar_incidents_found": true/false,
        "similar_incidents": [
            {
                "ticket_id": "ID",
                "title": "title", 
                "similarity_score": 0.0-1.0,
                "status": "Open/Resolved/Closed",
                "priority": "P0-P3",
                "resolution_summary": "how it was resolved",
                "lessons_learned": "key takeaways"
            }
        ],
        "external_solutions": [
            {
                "source": "StackOverflow/Web/Documentation",
                "summary": "solution summary",
                "relevance": "high/medium/low"
            }
        ],
        "create_new_ticket": true/false,
        "confidence_level": "high/medium/low",
        "recommendations": ["actionable recommendations"],
        "suggested_workarounds": ["immediate workaround options"]
    }
    
    Similarity threshold: Consider incidents with similarity > 0.7 as highly relevant.
    Focus on fintech-specific patterns: payment gateways, trading systems, compliance systems.
    """,
    tools=toolbox_tools + [search_tool, stackoverflow_tool, get_current_date],
)
solution_finder_tool = AgentTool(solution_finder)

# Ticket Creator Agent
ticket_creator = Agent(
    model="gemini-2.5-flash",
    name="ticket_creator", 
    instruction="""
    You are a project management specialist for fintech incident response.
    
    Your role:
    1. Create comprehensive JIRA tickets for new incidents
    2. Structure tickets for efficient L1/L2 response workflows  
    3. Include relevant context from similar resolved incidents
    4. Ensure fintech compliance and security requirements are captured
    5. Generate actionable acceptance criteria
    
    Input: incident_details, analysis_results, similar_incidents_context
    
    Use toolbox tools to:
    - Create new tickets with proper categorization
    - Include comprehensive descriptions with context
    - Set appropriate priority and assignee
    - Add relevant labels and metadata
    
    Output JSON format:
    {
        "ticket_created": true/false,
        "ticket_id": "generated_ticket_id", 
        "ticket_key": "TICKET-XXXXX",
        "title": "generated_title",
        "priority": "P0-P3 level", 
        "description": "comprehensive_description",
        "assignee": "assigned_user",
        "estimated_effort": "effort_estimate",
        "initial_response_steps": ["immediate actions for L1/L2"],
        "escalation_criteria": ["when to escalate"], 
        "context_included": "summary of historical context added"
    }
    
    Ticket Structure Requirements:
    - Title: Clear, searchable, includes system/component and impact
    - Description: Incident details, business impact, reproduction steps, context from similar issues
    - Priority: Based on business impact and regulatory implications
    - Acceptance Criteria: Clear resolution requirements with compliance considerations
    - Labels: System components, incident type, compliance tags (PCI, GDPR, SOX)
    
    Include fintech-specific elements:
    - Compliance impact assessment
    - Customer data exposure risk evaluation  
    - Financial impact estimates
    - Regulatory reporting requirements
    """,
    tools=toolbox_tools + [get_current_date],
)
ticket_creator_tool = AgentTool(ticket_creator)