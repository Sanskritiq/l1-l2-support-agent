# self_healing_agent/agent.py

from google.adk.agents import Agent
import json
from typing import Any, Dict

from .prompt import agent_instruction
from .tools.tools import (
    get_current_date, 
    incident_analyzer_tool, 
    solution_finder_tool, 
    ticket_creator_tool
)

root_agent = Agent(
    model="gemini-2.5-flash",
    name="rag_incident_agent", 
    instruction=agent_instruction,
    tools=[
        incident_analyzer_tool,
        solution_finder_tool,
        ticket_creator_tool,
        get_current_date
    ],
)