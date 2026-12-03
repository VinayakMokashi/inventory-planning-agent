from langchain_core.prompts import ChatPromptTemplate, SystemMessagePromptTemplate, HumanMessagePromptTemplate
from llm_provider import get_llm  # picks Cerebras, Groq or OpenAI from the keys in .env


# Initialize the model
llm = get_llm()  # temperature 0.1 as before; model depends on the provider

# System prompt
system_prompt = SystemMessagePromptTemplate.from_template(
    "You are an inventory management expert. Analyze inventory situations and provide clear reorder recommendations"
)

# User prompt template
user_prompt = HumanMessagePromptTemplate.from_template(
    """Should I reorder {product}? If so, how much?
    
Current stock: {current_stock} units
Average demand: {average_demand} units per day
Lead time: {lead_time} days

Provide your recommendation and reasoning."""
)

# Create chat prompt
chat_prompt = ChatPromptTemplate.from_messages([system_prompt, user_prompt])

# Create the chain
chain = chat_prompt | llm

# Example usage
response = chain.invoke({
    "product": "toothpaste",
    "current_stock": 20,
    "average_demand": 5,
    "lead_time": 4
})

print(response.content)