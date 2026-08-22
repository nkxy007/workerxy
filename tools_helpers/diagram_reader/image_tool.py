import traceback
from langchain_core.tools import BaseTool
from typing import List, Optional
from utils.ai_helper import AIHelper
import json
from pydantic import Field


import os
import sys 
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from misc_functions import timed_input
except ImportError:
    def timed_input(prompt: str, timeout: int = 30) -> str:
        return ""


PROMPT = """
   Given This network topology look thoroughly to the network diagram and gather:
            1. all links between devices group them per device to device interface name
            2. all network devices name and management IP address, 
            group them into a list and each network device is a dictionary object like: 
            {device_name: device-name, management_ip_address: ip-address, brand: brand,
            if brand is QFP it is a Cisco, if it is vMX it is Juniper
            3.a comprehensive output of the details configured in the network topology. 
            - add details about links between devices (interfaces name, link IP address and devices names)
            - For each routing protocol provide devices it is configured on and which IP address used
            - For each other feature provide important information visible 
            - identify if any feature like MPLS, GRE, VPLS, IPSEC, tunnels, ... is configured;
            - if BGP is enabled, check features like route-reflectors, peering details, confederations, and other BGP relevant features
            - for protocols like OSPF or EIGRP make sure you mention interface on which the protocol is enabled
            on the diagram that would allow to understand which devices it affects.
            NOTE: any interface starting with em like em2/ge-0/0/0 becomes like last part after em like ge-0/0/0
            ATTENTION: No same interface can be connecting to two different devices at the same time. 
            In such situation look carefully at the image once again and find the right interface names.
            IMPORTANT: before giving final answer think through your findings and have another look especially on 
            the device interfaces and the protocols then give your results in a json blob. 
"""

mocked_data_example =  [
      {
      "from_device": "PC1",
      "from_interface": "eth0",
      "to_device": "cisco-CSR-1",
      "to_interface": "Gi2",
      "link_ip": "192.168.10.0/24"
      },
      {
      "from_device": "cisco-CSR-1",
      "from_interface": "Gi1",
      "to_device": "vMX-RE-DC",
      "to_interface": "ge-0/0/1",
      "link_ip": "20.1.1.0/30"
      },
      {
      "from_device": "vMX-RE-DC",
      "from_interface": "ge-0/0/2",
      "to_device": "vMX-RE-BR2",
      "to_interface": "ge-0/0/0",
      "link_ip": "30.1.1.0/30"
      },
      {
      "from_device": "vMX-RE-BR2",
      "from_interface": "ge-0/0/1",
      "to_device": "PC2",
      "to_interface": "eth0",
      "link_ip": "192.168.20.0/24"
      },
      {
      "from_device": "cisco-CSR-1",
      "from_interface": "Gi1",
      "to_device": "vMX-RE-BR2",
      "to_interface": "ge-0/0/0",
      "link_ip": "GRE Tunnel 172.16.4.0/30 (OSPF Area 0)"
      },
      {"devices": [
      {
      "device_name": "cisco-CSR-1",
      "management_ip_address": "192.168.81.211",
      "brand": "Cisco"
      },
      {
      "device_name": "vMX-RE-DC",
      "management_ip_address": "192.168.81.212",
      "brand": "Juniper"
      },
      {
      "device_name": "vMX-RE-BR2",
      "management_ip_address": "192.168.81.213",
      "brand": "Juniper"
      }
      ]},
      {"details": {
      "links": [
      {
      "from": "PC1[eth0]",
      "to": "cisco-CSR-1[Gi2]",
      "network": "192.168.10.0/24"
      },
      {
      "from": "cisco-CSR-1[Gi1]",
      "to": "vMX-RE-DC[ge-0/0/1]",
      "network": "20.1.1.0/30"
      },
      {
      "from": "vMX-RE-DC[ge-0/0/2]",
      "to": "vMX-RE-BR2[ge-0/0/0]",
      "network": "30.1.1.0/30"
      },
      {
      "from": "vMX-RE-BR2[ge-0/0/1]",
      "to": "PC2[eth0]",
      "network": "192.168.20.0/24"
      },
      {
      "note": "There is a GRE tunnel between cisco-CSR-1 and vMX-RE-BR2 via Gi1 and ge-0/0/0, address: 172.16.4.0/30; OSPF Area 0 is carried via this tunnel."
      }
      ],
      "routing_protocols": {
      "BGP": {
      "asn": 65000,
      "devices": [
      {
      "device_name": "cisco-CSR-1",
      "ip": "management and/or external device IP"
      },
      {
      "device_name": "vMX-RE-DC",
      "ip": "management and/or external device IP (presume ge-0/0/1 or ge-0/0/2)"
      },
      {
      "device_name": "vMX-RE-BR2",
      "ip": "management and/or external device IP (presume ge-0/0/0 or ge-0/0/1)"
      }
      ],
      "features": {
      "route_reflector": "vMX-RE-DC"
      }
      },
      "OSPF": {
      "area": 0,
      "interfaces": [
      "cisco-CSR-1[Gi1]",
      "vMX-RE-BR2[ge-0/0/0]"
      ],
      "carried_on": "GRE Tunnel 172.16.4.0/30"
      }
      },
      "features": {
      "GRE": {
      "tunnel_interface": "cisco-CSR-1[Gi1] <-> vMX-RE-BR2[ge-0/0/0]",
      "address": "172.16.4.0/30",
      "purpose": "OSPF Area 0 adjacency"
      }
      },
      "DHCP": {
      "PC1": "yes",
      "PC2": "yes"
      }
      }}]


class DiagramInterpretorTool(BaseTool):
    name: str = "network_diagram_interpretor_tool"
    description: str = """This tool gets the data from an image 
    presented and shows the network devices, IP address, name and comprehensive output of the details configured in the topology"""
    key: Optional[str] = None
    model_name: str = os.getenv("VISION_MODEL", "gemini-3.5-flash")

    def _run(self, topology: str) -> str:
        # TODO: add another input of extra_info that can be used by agent to add extra info to the prompt context and add a {extra_info} at the end of the prommpt
        # i.e this can be added to indocate which device to ignore when rendering the topology or which devices to focus on
        output = ""
        print(f"Trying interpreting {topology}... with model {self.model_name}")
        ai_helper = AIHelper(self.key, model=self.model_name)

        try: 
            print("Encoding the image ...")
            encoded_image = ai_helper.encode_image(topology)
            image_type = "png"
            if topology.endswith("jpg") or topology.endswith("jpeg"):
                image_type = "jpeg"
            prompt = PROMPT
            print("Getting image analysis .... ")
            output = ai_helper.get_image_analysis(encoded_image, prompt, temperature=0.5, image_type=image_type)
            print("Image analysis completed")
        except Exception as e:
            print(f"failed with exception {e}")
            traceback.print_exc()
        
        return output
    
class DiagramSupervisorTool(BaseTool):
    name: str = "network_diagram_supervisor_tool"
    description: str = """This tool verify if the result of the image interpretation is equivalent to what is really
     on the network diagram"""
    key: Optional[str] = None
    model_name: str = os.getenv("VISION_MODEL", "gemini-3.5-flash")

    def _run(self, topology: str, previous_topology_interpretation: str) -> str:
        output = ""
        print(f"Trying interpreting {topology}...")
        ai_helper = AIHelper(self.key, model=self.model_name)

        try: 
            encoded_image = ai_helper.encode_image(topology)
            image_type = "png"
            if topology.endswith("jpg") or topology.endswith("jpeg"):
                image_type = "jpeg"
            extra_info = timed_input("Based on the diagram interreted by AI, do you have any thing extra to add?", timeout=30)
            prompt = f"""are you sure the following topology info reflects what is on the image:
             Double-check all interface assignments and connections carefully.
             Verify every detail device by device before answering.
             Attention: look carefully, take your time look carefully.
             Ensure no interface, IP, or connection detail is overlooked. 
             if the information is correct return the same info otherwise correct it, 
             replace what is wrong and return the full interpretation as a json blob.
             Before returning look at the json blob and make sure no conflicting information 
             if any fix it.
            Here is the prompt given initially that led to the interpretation you have to verify: <prompt> {PROMPT} <prompt>
            Here is the topology info to verify: <topology> {previous_topology_interpretation} <topology>
            Here is extra info from engineer(it can be empty): {extra_info}
            NOTE: any interface starting with em like em2/ge-0/0/0 becomes like last part after em like ge-0/0/0
            """
            print(f"The provided prompt: {prompt}")
            output = ai_helper.get_image_analysis(encoded_image, prompt, temperature=0.7, image_type=image_type)
            #output = gre_multivendor
        except Exception as e:
            print(f"failed with exception {e}")
        
        return output

prompt = """Given This network topology diagram gather all network devices name and IP address, 
            group them into a list and each network device is a dictionary object like: 
            {device_name: device-name, management_ip_address: ip-address, brand: brand,
            if brand is QFP it is a Cisco, if it is vMX it is Juniper
            IMPORTANT: add one more entry in the list which is a  comprehensive output of the details 
            configured in the network topology. 
            - add details about links between devices (interfaces name, link IP address and devices names)
            - For each routing protocol provide devices it is configured
            on and which IP address used
            - for each other feature provide important information visible 
            on the diagram that would allow to understand which devices it affects.
            """

special_prompt = """
"Analyze the provided network diagram and extract all relevant details. Please organize the output into clear sections. For each section, follow these guidelines:

    Devices: List all network devices shown in the diagram, including:
        Device name
        Management IP address, if present
        Device brand (e.g., Juniper or Cisco)
        Role or function if it’s apparent from the context (e.g., router, switch, PC).

    Interfaces and Connections:
        For each connection between devices, list:
            The names of the devices connected.
            The interface names for both ends of each connection (use only the part after 'em' if prefixed).
            The IP address or subnet of each link if shown in the diagram.
        Specify any DHCP-assigned networks and indicate which devices or interfaces are configured for DHCP.

    Routing Protocols:
        Identify any routing protocols (e.g., OSPF, BGP) configured in the network.
        List the devices on which each protocol is enabled and specify the areas or domain numbers (e.g., OSPF Area 0).
        Note any relevant IP addresses or interfaces participating in these routing domains.

    Special Features or Tunnels:
        Identify any special configurations, such as GRE tunnels, firewalls, or VPNs.
        Provide details of these configurations, including devices involved, tunnel IP addresses, and any visible parameters.

    Summary: Provide a concise summary of the topology that includes:
        A high-level overview of the network setup.
        Key functional areas, such as links between subnets, any segmentation for different network areas, and the purpose of any tunnels or protocols.
        Any apparent roles of specific devices or configurations that might impact the network's behavior or security.

Please ensure the response is comprehensive and organized for clarity. Additionally, format the response with clear section headers for each category so it’s easy to navigate."

"""

prompt_claude = '''
Given This network topology look thoroughly to the network diagram and gather:
            1. all links between devices group them per device to device interface name
            2. all network devices name and management IP address, 
            group them into a list and each network device is a dictionary object like: 
            {device_name: device-name, management_ip_address: ip-address, brand: brand,
            if brand is QFP it is a Cisco, if it is vMX it is Juniper
            3.a comprehensive output of the details configured in the network topology. 
            - add details about links between devices (interfaces name, link IP address and devices names)
            - for each device connected to multiple devices determine links on each device.
            - For each routing protocol provide devices it is configured on and which IP address used
            - For each other feature provide important information of that feature visible 
            on the diagram that would allow to understand which devices it affects.
            NOTE: any interface starting with em like em2/ge-0/0/0 becomes like last part after em like ge-0/0/0
            ATTENTION: No same interface can be connecting to two different devices at the same time. 
            In such situation look carefully at the image once again and find the right interface names.
            IMPORTANT: before giving final answer think through your findings and have another look especially 
            on the device interfaces and the protocols then give your results in a json blob.
'''

prompt_claude_upgraded = """
Given This network topology look thoroughly to the network diagram and gather:
            1. all links between devices group them per device to device interface name
            2. all network devices name and management IP address,
            group them into a list and each network device is a dictionary object like:
            {device_name: device-name, management_ip_address: ip-address, brand: brand,
            if brand is QFP it is a Cisco, if it is vMX it is Juniper
            3.a comprehensive output of the details configured in the network topology.
            - add details about links between devices (interfaces name, link IP address and devices names)
            - For each routing protocol provide devices it is configured on and which IP address used
            - For each other feature provide important information visible
            - identify if any feature like MPLS, GRE, VPLS, IPSEC, tunnels, ... is configured
            - if BGP is enabled, check features like route-reflectors, peering details, confederations, and other BGP relevant features, 
            - for protocols like OSPF or EIGRP make sure you mention interface on which the protocol is enabled
            on the diagram that would allow to understand which devices it affects.    - For each routing protocol provide:
                * The exact interfaces/links where it is enabled (be careful to only include interfaces explicitly marked with the protocol)
                * Do not assume a protocol runs on an interface unless it is clearly indicated in the diagram
                * Pay special attention to dashed lines and annotations - they often indicate virtual interfaces or tunnels where protocols are running
                * For OSPF specifically, only mark interfaces as running OSPF if they are explicitly labeled with "OSPF" or "OSPF Area X, or the OSPF circle covers them"
            NOTE: any interface starting with em like em2/ge-0/0/0 becomes like last part after em like ge-0/0/0
            ATTENTION: No same interface can be connecting to two different devices at the same time.
            In such situation look carefully at the image once again and find the right interface names.
            IMPORTANT: before giving final answer think through your findings and have another look especially on
            the device interfaces and the protocols then give your results in a json blob.
"""