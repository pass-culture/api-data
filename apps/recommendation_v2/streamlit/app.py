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

import streamlit as st


def main():
    home_page = st.Page(HOME_PAGE_PATH, title="Accueil", icon="🏠", default=True)
    endpoint_pages = [st.Page(page.path, title=page.title, icon=page.icon) for page in ENDPOINT_PAGES]
    qpi_workflow_page = st.Page(
        QPI_WORKFLOW_PAGE_PATH,
        title=QPI_WORKFLOW_PAGE_TITLE,
        icon=QPI_WORKFLOW_PAGE_ICON,
    )

    st.navigation({"": [home_page], "Endpoints": endpoint_pages, "Outils locaux": [qpi_workflow_page]}).run()


if __name__ == "__main__":
    main()
