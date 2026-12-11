"""Portfolio Monitor: Streamlit entry point and navigation."""

import streamlit as st

from pages import analysis, history, positions, settings

st.set_page_config(page_title="Portfolio Monitor", layout="wide")

navigation = st.navigation(
    [
        st.Page(positions.render, title="Positions", default=True, url_path="positions"),
        st.Page(history.render, title="History", url_path="history"),
        st.Page(analysis.render, title="Analysis", url_path="analysis"),
        st.Page(settings.render, title="Settings", url_path="settings"),
    ]
)
navigation.run()
