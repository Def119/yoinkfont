import React, {useLayoutEffect, useRef} from "react";
import {createRoot} from "react-dom/client";
import {flushSync} from "react-dom";
import CameraOutlined from "@ant-design/icons/CameraOutlined";
import FileSearchOutlined from "@ant-design/icons/FileSearchOutlined";
import FontSizeOutlined from "@ant-design/icons/FontSizeOutlined";
import ConfigProvider from "antd/es/config-provider";
import Tabs from "antd/es/tabs";

const sections = [
  ["capture", "Capture", CameraOutlined],
  ["inspect", "Review", FileSearchOutlined],
  ["specimen", "Specimen", FontSizeOutlined],
];

const theme = {
  token: {
    colorPrimary: "#244b79", colorText: "#202724", colorTextSecondary: "#505c57",
    colorBorderSecondary: "#dcdfd9", fontFamily: '"IBM Plex Sans", "Segoe UI", system-ui, sans-serif',
    borderRadius: 7,
  },
  components: {
    Tabs: {cardBg: "#f3f4f1", itemSelectedColor: "#244b79", cardPadding: "10px 16px", cardGutter: 4},
  },
};

function ExistingContent({element}) {
  const container = useRef(null);
  useLayoutEffect(() => {
    container.current.append(element);
  }, [element]);
  return <div ref={container} />;
}

export function mountWorkspaceTabs(container, onChange) {
  const status = document.getElementById("status");
  const items = sections.map(([key, label, Icon]) => ({
    key, label, icon: <Icon aria-hidden="true" />, forceRender: true,
    children: <ExistingContent element={document.getElementById(key)} />,
  }));
  const root = createRoot(container);
  return (activeKey) => flushSync(() => {
    root.render(
      <ConfigProvider theme={theme} wave={{disabled: true}}>
        <Tabs id="workspace" type="card" activeKey={activeKey} items={items} onChange={onChange}
          animated={{inkBar: false, tabPane: false}}
          renderTabBar={(props, DefaultTabBar) => (
            <>
              <DefaultTabBar {...props} />
              <ExistingContent element={status} />
            </>
          )} />
      </ConfigProvider>,
    );
  });
}
