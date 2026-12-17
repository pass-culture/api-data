"""
Main entry point for the Streamlit Recommendation Application.

Routes between the home page and one page per Recommendation API V2 endpoint
(see `endpoint_pages.py`).
"""

from endpoint_pages import ENDPOINT_PAGES
from endpoint_pages import HOME_PAGE_PATH
from endpoint_pages import QPI_WORKFLOW_PAGE_ICON
from endpoint_pages import QPI_WORKFLOW_PAGE_PATH
from endpoint_pages import QPI_WORKFLOW_PAGE_TITLE
from streamlit_env_config import is_targeting_local_api

import streamlit as st


def main():
    home_page = st.Page(HOME_PAGE_PATH, title="Accueil", icon="🏠", default=True)
    endpoint_pages = [st.Page(page.path, title=page.title, icon=page.icon) for page in ENDPOINT_PAGES]
    pages = {"": [home_page], "Endpoints": endpoint_pages}
    if is_targeting_local_api():
        pages["Outils locaux"] = [
            st.Page(QPI_WORKFLOW_PAGE_PATH, title=QPI_WORKFLOW_PAGE_TITLE, icon=QPI_WORKFLOW_PAGE_ICON)
        ]

    st.navigation(pages).run()


if __name__ == "__main__":
    main()
