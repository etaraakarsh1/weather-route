import streamlit as st
import subprocess
import sys

st.title("🌍 Weather-Aware Food & Travel Recommender")

# User inputs
city = st.text_input("Enter City", "Lucknow")
meal = st.radio("Meal", ["lunch", "dinner"], index=1)
diet = st.radio("Diet Preference", ["vegan", "vegetarian", "non-vegetarian"], index=1)
people = st.number_input("Number of People", min_value=1, max_value=20, value=2)
cuisines = st.text_input("Preferred Cuisines (comma-separated)", "italian,mediterranean")

if st.button("Get Recommendations"):
    # Run your CLI script programmatically
    cmd = [
        sys.executable, "main-food.py",
        "--city", city,
        "--meal", meal,
        "--diet", diet,
        "--people", str(people),
        "--cuisines", cuisines,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    st.text(result.stdout)
    if result.stderr:
        st.error(result.stderr)
